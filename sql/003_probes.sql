-- 003：主动探测（Probe Engine）
-- 定位：被动接入之外的第二条腿——平台自己去查，而不是等别人来报。
-- 关键约束：探测结果必须复用同一套信号/去重/推送，不允许另建一条通知链路。

-- 1) 允许 probe 作为来源种类
DO $$
BEGIN
    ALTER TABLE alert_source DROP CONSTRAINT IF EXISTS alert_source_kind_check;
    ALTER TABLE alert_source ADD CONSTRAINT alert_source_kind_check
        CHECK (kind IN ('alertmanager', 'generic', 'zabbix', 'cloudevents', 'probe'));
END $$;

-- 2) 探测目标（配置驱动：改库即生效，不用改代码重启）
CREATE TABLE IF NOT EXISTS probe_targets (
    id              serial PRIMARY KEY,
    name            text NOT NULL UNIQUE,
    kind            text NOT NULL CHECK (kind IN ('http', 'tcp', 'promql')),
    config          jsonb NOT NULL DEFAULT '{}'::jsonb,
    interval_s      integer NOT NULL DEFAULT 60 CHECK (interval_s >= 5),
    timeout_s       integer NOT NULL DEFAULT 5  CHECK (timeout_s >= 1),
    severity        text    NOT NULL DEFAULT 'P1' CHECK (severity IN ('P0', 'P1', 'P2')),
    -- 抖动抑制：连续 N 次失败才算故障，连续 M 次成功才算恢复
    consecutive_fail integer NOT NULL DEFAULT 2 CHECK (consecutive_fail >= 1),
    consecutive_ok   integer NOT NULL DEFAULT 1 CHECK (consecutive_ok >= 1),
    entity_kind     text NOT NULL DEFAULT 'service',
    entity_id       text NOT NULL DEFAULT '',
    environment     text NOT NULL DEFAULT '',
    enabled         boolean NOT NULL DEFAULT true,
    -- 运行态
    last_run_at     timestamptz,
    last_status     text NOT NULL DEFAULT 'unknown',   -- unknown | ok | fail
    fail_streak     integer NOT NULL DEFAULT 0,
    ok_streak       integer NOT NULL DEFAULT 0,
    last_error      text NOT NULL DEFAULT '',
    alert_id        bigint,                            -- 当前探测失败对应的告警行（恢复时关它）
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_probe_due ON probe_targets (enabled, last_run_at) WHERE enabled;

-- 3) 探测执行记录（「为什么没告警」比「为什么告警」更难查）
CREATE TABLE IF NOT EXISTS probe_runs (
    id           bigserial PRIMARY KEY,
    target_id    integer NOT NULL REFERENCES probe_targets(id) ON DELETE CASCADE,
    started_at   timestamptz NOT NULL DEFAULT now(),
    duration_ms  integer NOT NULL DEFAULT 0,
    ok           boolean NOT NULL,
    status_code  integer,
    error        text NOT NULL DEFAULT '',
    detail       jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_probe_runs_target ON probe_runs (target_id, started_at DESC);

-- 4) 运营视图：当前故障的探测目标
CREATE OR REPLACE VIEW v_probe_failing AS
SELECT id, name, kind, severity, entity_kind, entity_id, environment,
       fail_streak, last_error, last_run_at
FROM probe_targets
WHERE enabled AND last_status = 'fail'
ORDER BY severity, last_run_at DESC;
