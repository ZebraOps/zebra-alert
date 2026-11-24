-- 018：陈旧告警自动过期（事件类型 auto_expired）
--
-- 背景：演示/测试灌进来的告警会一直 firing。它们不占资源，但把度量搞坏了——
-- MTTA 498 分钟、短命告警占比、噪声排名全被这些「永远没人处理」的告警污染。
--
-- 处理原则：**默认不关**。只有显式指定来源或 force=1 才会动，
-- 因为「自动关掉一条还没解决的真实告警」比「多留几条测试数据」危险得多。

-- 注意：AUTOINIT 每次启动按文件名顺序重放全部迁移，
-- 所以 013 的约束也必须包含 auto_expired，否则重放到 013 时就先报 CheckViolation。
ALTER TABLE alert_events DROP CONSTRAINT IF EXISTS alert_events_kind_check;
ALTER TABLE alert_events ADD CONSTRAINT alert_events_kind_check
  CHECK (kind = ANY (ARRAY[
    'ingested','repeated','resolved','reopened','resolved_repeat',
    'acked','silenced','notified','escalated',
    'auto_expired'          -- 维护任务判定的陈旧告警
  ]));
