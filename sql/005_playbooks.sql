-- 005：告警 → 处置编排（playbook 绑定）
-- 定位：ZebraAlert 只负责「这条告警该跑哪个预案」，执行、审批、验证全在 ZebraJob。
-- 冷却时间必须有：一次故障会持续重发同一条告警，没有冷却就会把预案跑成风暴。

CREATE TABLE IF NOT EXISTS alert_playbooks (
    id               serial PRIMARY KEY,
    name             text NOT NULL UNIQUE,
    -- 匹配条件：{"severity":["P0"], "service":"go-demo", "name_contains":"HighError", "signal_kind":"metric_alert"}
    match            jsonb NOT NULL DEFAULT '{}'::jsonb,
    job_name         text NOT NULL,          -- ZebraJob 里的任务名
    cooldown_minutes integer NOT NULL DEFAULT 30 CHECK (cooldown_minutes >= 0),
    enabled          boolean NOT NULL DEFAULT true,
    last_fired_at    timestamptz,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS alert_playbook_runs (
    id          bigserial PRIMARY KEY,
    playbook_id integer NOT NULL REFERENCES alert_playbooks(id) ON DELETE CASCADE,
    alert_id    bigint,
    job_name    text NOT NULL,
    status      text NOT NULL CHECK (status IN ('triggered', 'skipped_cooldown', 'failed')),
    error       text NOT NULL DEFAULT '',
    payload     jsonb NOT NULL DEFAULT '{}'::jsonb,
    at          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_pb_runs ON alert_playbook_runs (playbook_id, at DESC);

-- 注意：加列不能用 CREATE OR REPLACE（PG 不允许改列名/插列），必须先 DROP
DROP VIEW IF EXISTS v_playbook_activity;
CREATE VIEW v_playbook_activity AS
SELECT p.id, p.name, p.match, p.job_name, p.enabled, p.cooldown_minutes, p.last_fired_at,
       (SELECT count(*) FROM alert_playbook_runs r WHERE r.playbook_id = p.id
          AND r.status = 'triggered' AND r.at > now() - interval '24 hours') AS fired_24h
FROM alert_playbooks p;
