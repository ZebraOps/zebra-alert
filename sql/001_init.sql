-- ZebraAlert 初始 schema（2026-11-20）
-- 设计约束：
--   1. 告警表与 AI 侧完全解耦：ZebraAgent 只通过 HTTP 读告警，不直接读表
--   2. 每条告警有唯一 dedupe_key（同一指纹只留一行，靠 repeat_count 计数）
--   3. 所有状态变化都写 alert_events，保证「谁在什么时候确认/升级/静默」可回放

CREATE TABLE IF NOT EXISTS alert_source (
    id          serial PRIMARY KEY,
    name        text NOT NULL UNIQUE,
    kind        text NOT NULL CHECK (kind IN ('alertmanager', 'generic', 'zabbix')),
    enabled     boolean NOT NULL DEFAULT true,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS alerts (
    id              bigserial PRIMARY KEY,
    source_id       integer NOT NULL REFERENCES alert_source(id),
    dedupe_key      text NOT NULL,
    name            text NOT NULL,
    severity        text NOT NULL CHECK (severity IN ('P0', 'P1', 'P2')),
    status          text NOT NULL CHECK (status IN ('firing', 'resolved')),
    service         text NOT NULL DEFAULT '',
    environment     text NOT NULL DEFAULT '',
    summary         text NOT NULL DEFAULT '',
    description     text NOT NULL DEFAULT '',
    labels          jsonb NOT NULL DEFAULT '{}'::jsonb,
    annotations     jsonb NOT NULL DEFAULT '{}'::jsonb,
    starts_at       timestamptz NOT NULL,
    ends_at         timestamptz,
    last_seen_at    timestamptz NOT NULL DEFAULT now(),
    repeat_count    integer NOT NULL DEFAULT 1,
    ack_at          timestamptz,
    ack_by          text,
    silenced_until  timestamptz,
    escalated_at    timestamptz,
    notified_at     timestamptz,
    related_changes jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source_id, dedupe_key)
);

CREATE INDEX IF NOT EXISTS idx_alerts_status      ON alerts (status, starts_at DESC);
CREATE INDEX IF NOT EXISTS idx_alerts_severity    ON alerts (severity, status);
CREATE INDEX IF NOT EXISTS idx_alerts_service     ON alerts (service, environment);
CREATE INDEX IF NOT EXISTS idx_alerts_firing      ON alerts (last_seen_at DESC) WHERE status = 'firing';

CREATE TABLE IF NOT EXISTS alert_events (
    id          bigserial PRIMARY KEY,
    alert_id    bigint NOT NULL REFERENCES alerts(id) ON DELETE CASCADE,
    kind        text NOT NULL CHECK (kind IN ('ingested', 'repeated', 'resolved', 'reopened', 'acked', 'silenced', 'notified', 'escalated')),
    actor       text NOT NULL DEFAULT '',
    payload     jsonb NOT NULL DEFAULT '{}'::jsonb,
    at          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_alert_events_alert ON alert_events (alert_id, at DESC);

CREATE TABLE IF NOT EXISTS alert_notifications (
    id          bigserial PRIMARY KEY,
    alert_id    bigint REFERENCES alerts(id) ON DELETE CASCADE,
    channel     text NOT NULL,
    target      text NOT NULL DEFAULT '',
    status      text NOT NULL CHECK (status IN ('sent', 'skipped', 'failed')),
    error       text NOT NULL DEFAULT '',
    payload     jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_alert_notifications_alert ON alert_notifications (alert_id, created_at DESC);

CREATE TABLE IF NOT EXISTS alert_silences (
    id          serial PRIMARY KEY,
    matchers    jsonb NOT NULL,              -- [{"name":"service","value":"go-demo","isRegex":false}]
    starts_at   timestamptz NOT NULL DEFAULT now(),
    ends_at     timestamptz NOT NULL,
    reason      text NOT NULL DEFAULT '',
    created_by  text NOT NULL DEFAULT '',
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_alert_silences_window ON alert_silences (ends_at DESC);

-- 运营视图：当前未恢复告警
CREATE OR REPLACE VIEW v_open_alerts AS
SELECT a.id, a.severity, a.service, a.environment, a.name, a.summary,
       a.starts_at, a.last_seen_at, a.repeat_count, a.ack_at, a.ack_by,
       a.silenced_until, a.escalated_at, s.name AS source
FROM alerts a
JOIN alert_source s ON s.id = a.source_id
WHERE a.status = 'firing';

-- 运营视图：最近 24 小时按严重度统计（给看板用）
CREATE OR REPLACE VIEW v_alert_24h AS
SELECT severity,
       count(*) FILTER (WHERE status = 'firing')   AS firing,
       count(*) FILTER (WHERE status = 'resolved') AS resolved,
       count(*)                                    AS total,
       round(avg(EXTRACT(EPOCH FROM (COALESCE(ends_at, now()) - starts_at)))::numeric, 1) AS avg_duration_s
FROM alerts
WHERE starts_at > now() - interval '24 hours'
GROUP BY severity;
