-- 006：抖动抑制（flapping）
-- 背景：一条规则反复 firing→resolved→firing，会把值班逼到关通知；
-- 一旦关掉通知，真正的故障也一起被静音。这是运维里最常见的事故链。
-- 做法：短时间内多次翻转 → 标记 flapping → 停止立即推送，只进摘要。

ALTER TABLE alerts ADD COLUMN IF NOT EXISTS flip_count      integer NOT NULL DEFAULT 0;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS flapping        boolean NOT NULL DEFAULT false;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS last_resolved_at timestamptz;

CREATE OR REPLACE VIEW v_alert_noise AS
SELECT service, name, severity, count(*) AS occurrences,
       sum(repeat_count) AS total_signals,
       sum(flip_count)   AS total_flips,
       bool_or(flapping) AS ever_flapping
FROM alerts
WHERE last_seen_at > now() - interval '24 hours'
GROUP BY service, name, severity
ORDER BY total_flips DESC, occurrences DESC
LIMIT 20;
