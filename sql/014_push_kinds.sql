-- 014：推送记录支持非告警推送（值班变更），并加通道健康度所需的索引
--
-- 原来 alert_notifications.alert_id 是 NOT NULL 外键：值班变更通知不属于任何告警，
-- 塞不进去，于是「这个通道 24 小时成功率多少」根本算不出来——只能逐条翻日志。
--
-- 改动：
--   alert_id 可空（非告警推送为 NULL）
--   kind 区分推送类型：alert | shift | digest | test
ALTER TABLE alert_notifications ALTER COLUMN alert_id DROP NOT NULL;
ALTER TABLE alert_notifications ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'alert';

-- 约束要幂等：AUTOINIT 每次启动都会重放。
ALTER TABLE alert_notifications DROP CONSTRAINT IF EXISTS alert_notifications_kind_check;
ALTER TABLE alert_notifications
  ADD CONSTRAINT alert_notifications_kind_check
  CHECK (kind IN ('alert', 'shift', 'digest', 'test'));

CREATE INDEX IF NOT EXISTS idx_alert_notifications_channel
  ON alert_notifications (channel, created_at DESC);
