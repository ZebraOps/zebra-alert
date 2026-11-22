-- 008：告警 ↔ 拓扑关联（影响面快照）
--
-- 边界：ZebraAlert 仍然不存拓扑。这里只存「这条告警发生时算出来的影响面快照」，
--       用于回答「这条告警会影响谁」；拓扑本身在平台（agent_api）里。
--
-- 为什么存快照而不是每次现查：
--   ① 事后复盘要看「当时的影响面」，现查会得到今天（可能已改变）的拓扑；
--   ② 告警量大时不能让一条告警查询阻塞在拓扑服务上。

ALTER TABLE alerts ADD COLUMN IF NOT EXISTS related_topology jsonb;
