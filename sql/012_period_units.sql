-- 012：值班周期支持 小时 / 天 / 周 / 月
--
-- 原来只有 period_hours（12 = 白夜两班倒）。实际排班里更常见的是「每周一换」「每月一换」，
-- 用小时近似会漂移：1 个月不是 720 小时，跨月边界一错，值班人整月都是错的。
--
-- 规则：
--   period_unit ∈ hour | day | week | month，period_count 是「每几个」
--   月按自然月加（1-31 加一月 -> 2-28/29），不做 30 天近似
ALTER TABLE oncall_rotations ADD COLUMN IF NOT EXISTS period_unit text NOT NULL DEFAULT 'day';
ALTER TABLE oncall_rotations ADD COLUMN IF NOT EXISTS period_count integer NOT NULL DEFAULT 1;

-- 老数据：period_hours 能被 168/24 整除的按周/天，否则按小时
UPDATE oncall_rotations
   SET period_unit = CASE
         WHEN period_hours % 168 = 0 THEN 'week'
         WHEN period_hours % 24 = 0 THEN 'day'
         ELSE 'hour'
       END,
       period_count = CASE
         WHEN period_hours % 168 = 0 THEN period_hours / 168
         WHEN period_hours % 24 = 0 THEN period_hours / 24
         ELSE period_hours
       END
 WHERE period_unit IS NULL OR period_unit = '' OR period_count IS NULL OR period_count = 0;

-- AUTOINIT 每次启动都会把所有迁移重放一遍，所以这里必须先 DROP IF EXISTS，
-- 否则第二次启动就 DuplicateObject，服务直接起不来（踩过）。
ALTER TABLE oncall_rotations DROP CONSTRAINT IF EXISTS oncall_rotations_period_unit_chk;
ALTER TABLE oncall_rotations
  ADD CONSTRAINT oncall_rotations_period_unit_chk
  CHECK (period_unit IN ('hour', 'day', 'week', 'month')) NOT VALID;

ALTER TABLE oncall_rotations DROP CONSTRAINT IF EXISTS oncall_rotations_period_count_chk;
ALTER TABLE oncall_rotations
  ADD CONSTRAINT oncall_rotations_period_count_chk
  CHECK (period_count >= 1 AND period_count <= 60) NOT VALID;
