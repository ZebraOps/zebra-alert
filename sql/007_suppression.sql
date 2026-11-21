-- 007：父告警抑制子告警（parent / child suppression）
--
-- 场景：一台宿主机/一个集群挂了，它下面的 pod、服务、探针会同时炸出几十条。
-- 值班要的不是 60 条「各自都在报」，而是 1 条「这个节点挂了，连带 59 条」。
--
-- 判定不依赖拓扑服务：用告警自带的 labels 建立父子关系（host / node / cluster）。
--   parent: entity_kind in (host, node, cluster)
--   child : labels->>'host' = parent.entity_id   或   labels->>'node' = parent.entity_id
-- 这样只要采集侧把 host 标签打上，抑制立刻可用；没有标签就不抑制（宁可不抑制，也不误抑制）。

ALTER TABLE alerts ADD COLUMN IF NOT EXISTS suppressed_by bigint;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS suppressed_at timestamptz;

CREATE INDEX IF NOT EXISTS idx_alerts_suppressed_by ON alerts (suppressed_by);

-- 列表默认视图：抑制关系与被谁抑制一目了然
DROP VIEW IF EXISTS v_alert_list;
CREATE VIEW v_alert_list AS
SELECT a.*, p.name AS suppressed_by_name, p.entity_id AS suppressed_by_entity,
       p.severity AS suppressed_by_severity
FROM alerts a LEFT JOIN alerts p ON p.id = a.suppressed_by;
