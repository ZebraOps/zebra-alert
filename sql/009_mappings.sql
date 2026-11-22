-- 009：字段映射模板（新接一个告警源不用改代码）
--
-- 目标：接入一个新来源 ≤ 30 分钟，全程改配置不改代码：
--   1) POST /alert/api/mappings 建模板（字段路径 + 严重级别映射）
--   2) POST /alert/api/mappings/{name}/test 用真实样本试映射（不落库）
--   3) POST /alert/api/ingest/map/{name} 让该源往这个地址发
--
-- 模板只描述「怎么读字段」，不做逻辑判断：能算的东西（实体、指纹、去重）
-- 仍然交给 normalize 统一处理，避免每个源一套规则。

CREATE TABLE IF NOT EXISTS alert_source_mappings (
    id          bigserial PRIMARY KEY,
    name        text NOT NULL UNIQUE,
    description text NOT NULL DEFAULT '',
    source_kind text NOT NULL DEFAULT 'generic',
    mapping     jsonb NOT NULL DEFAULT '{}'::jsonb,
    enabled     boolean NOT NULL DEFAULT true,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- 一个可直接抄的样板：大多数云监控/中间件告警都是这个形状
INSERT INTO alert_source_mappings (name, description, source_kind, mapping)
VALUES (
  'sample-cloud-monitor',
  '样例：云监控类告警（含 labels，status 用 firing/resolved）',
  'generic',
  '{
    "items_path": "data.alerts",
    "fields": {
      "name": "alertName|name|title",
      "severity": "level|severity",
      "service": "labels.service|service",
      "environment": "labels.env|environment",
      "entity_id": "labels.instance|instance",
      "summary": "message|summary",
      "status": "status"
    },
    "labels_path": "labels",
    "severity_map": {"critical": "P0", "error": "P0", "warning": "P1", "info": "P2"},
    "defaults": {"severity": "P2", "status": "firing"}
  }'::jsonb
)
ON CONFLICT (name) DO NOTHING;
