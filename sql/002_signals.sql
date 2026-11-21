-- 002：统一信号模型（见 docs/INGESTION-DESIGN.md §2/§8）
-- 目的：让「云事件 / 指标告警 / 中间件事件 / 日志异常」落在同一张表上，且能跨源关联。
-- 全部 IF NOT EXISTS，可重复执行。

ALTER TABLE alerts ADD COLUMN IF NOT EXISTS signal_kind text  NOT NULL DEFAULT 'unknown';
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS entity_kind text  NOT NULL DEFAULT '';
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS entity_id   text  NOT NULL DEFAULT '';
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS source_ref  jsonb NOT NULL DEFAULT '{}'::jsonb;

-- 跨源关联按实体查：同一个 db-01 上的所有信号要能一次捞出来
CREATE INDEX IF NOT EXISTS idx_alerts_entity ON alerts (entity_kind, entity_id, last_seen_at DESC);

-- 新的来源种类白名单（原来的 CHECK 只允许三种）
-- 注意：这里必须包含后续迁移（003 的 probe）会用到的值，
-- 否则老库已有 probe 行时，重放 002 会因约束校验失败导致服务起不来（踩过一次）
DO $$
BEGIN
    ALTER TABLE alert_source DROP CONSTRAINT IF EXISTS alert_source_kind_check;
    ALTER TABLE alert_source ADD CONSTRAINT alert_source_kind_check
        CHECK (kind IN ('alertmanager', 'generic', 'zabbix', 'cloudevents', 'probe'));
END $$;

INSERT INTO alert_source (name, kind) VALUES ('cloudevents', 'cloudevents')
ON CONFLICT (name) DO NOTHING;

-- 看板：按信号种类分布（判断「是不是变成了告警垃圾桶」）
CREATE OR REPLACE VIEW v_alert_by_kind AS
SELECT signal_kind,
       severity,
       count(*) FILTER (WHERE status = 'firing') AS firing,
       count(*) AS total
FROM alerts
WHERE last_seen_at > now() - interval '24 hours'
GROUP BY signal_kind, severity
ORDER BY signal_kind, severity;
