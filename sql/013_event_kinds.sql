-- 013：alert_events 允许 resolved_repeat
--
-- store.fingerprint 里「已 resolved 的告警又被同指纹打到」会写 action='resolved_repeat'，
-- 但 001 的 check 约束只列了 8 种 kind，于是这条事件永远插不进去：
--   CheckViolation: new row for relation "alert_events" violates check constraint
-- 表现是「重复告警没有事件记录」，排查时看不到任何痕迹。
--
-- 约束要幂等：AUTOINIT 每次启动都重放全部迁移。
ALTER TABLE alert_events DROP CONSTRAINT IF EXISTS alert_events_kind_check;
ALTER TABLE alert_events
  ADD CONSTRAINT alert_events_kind_check
  CHECK (kind IN ('ingested', 'repeated', 'resolved', 'reopened', 'resolved_repeat',
                  'acked', 'silenced', 'notified', 'escalated',
                  'auto_expired'));   -- 018 起由维护任务写入；这里也列上，否则重放时旧约束会先炸
