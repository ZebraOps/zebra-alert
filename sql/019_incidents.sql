-- 019：事件聚合（L4）
--
-- 之前只有「父告警压子告警」：一次故障里 20 条告警仍然并排躺在列表里，
-- 值班的人要自己一条条看，才知道它们其实是同一件事。
--
-- 模型：
--   alert_incidents        一次故障 = 一个事件；事件是**人看的东西**，告警是机器产物
--   alerts.incident_id     告警归属哪个事件（可空：老数据、单条噪声不聚合）
--
-- 聚合规则（写死，不做可配置 DSL）：
--   同一 service + 同一环境 + 30 分钟窗口内有新增 activity → 归入同一事件
--   事件内所有告警都 resolved → 事件自动关闭
--
-- 为什么不做「按拓扑聚合」：拓扑会变，事件要稳定；先按最容易解释的维度做。

CREATE TABLE IF NOT EXISTS alert_incidents (
    id            bigserial PRIMARY KEY,
    incident_key  text NOT NULL,              -- service|environment（聚合维度）
    title         text NOT NULL DEFAULT '',
    service       text NOT NULL DEFAULT '',
    environment   text NOT NULL DEFAULT '',
    severity      text NOT NULL DEFAULT 'P2', -- 事件内最高级别
    status        text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    alert_count   int  NOT NULL DEFAULT 0,
    open_count    int  NOT NULL DEFAULT 0,    -- 其中还没恢复的
    first_seen_at timestamptz NOT NULL DEFAULT now(),
    last_seen_at  timestamptz NOT NULL DEFAULT now(),
    closed_at     timestamptz,
    closed_by     text NOT NULL DEFAULT '',
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_incidents_open ON alert_incidents (status, last_seen_at DESC);
CREATE INDEX IF NOT EXISTS idx_incidents_key ON alert_incidents (incident_key, status);

ALTER TABLE alerts ADD COLUMN IF NOT EXISTS incident_id bigint;
CREATE INDEX IF NOT EXISTS idx_alerts_incident ON alerts (incident_id) WHERE incident_id IS NOT NULL;

-- 事件视图：值班页直接用，避免前端自己算
DROP VIEW IF EXISTS v_open_incidents;
CREATE VIEW v_open_incidents AS
SELECT i.id, i.title, i.service, i.environment, i.severity, i.alert_count, i.open_count,
       i.first_seen_at, i.last_seen_at,
       (SELECT jsonb_agg(jsonb_build_object('id', a.id, 'name', a.name, 'status', a.status,
                                            'severity', a.severity, 'entity_id', a.entity_id)
                         ORDER BY a.severity, a.id)
          FROM alerts a WHERE a.incident_id = i.id) AS alerts
  FROM alert_incidents i
 WHERE i.status = 'open'
 ORDER BY i.severity, i.last_seen_at DESC;
