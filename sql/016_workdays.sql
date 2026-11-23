-- 016：工作日 / 节假日值班
--
-- 之前值班表按自然日轮换：周末、春节照常换人。现实是——节假日在的人可能根本不在电脑前，
-- 而「今天没人值班」比「换错人」更危险。
--
-- 模型：
--   oncall_rotations.workdays_only = true  →  只在工作日交接；非工作日由上一个工作日的人继续值
--   oncall_holidays                         →  节假日（kind=holiday）与调休上班（kind=workday）
--
-- 为什么调休要单独有 kind：中国的「周六上班」是真实工作日，只按 weekday 判断会把它当休息日，
-- 于是周六没人交接、值班表整体错位一天。
CREATE TABLE IF NOT EXISTS oncall_holidays (
    day    date PRIMARY KEY,
    name   text NOT NULL DEFAULT '',
    kind   text NOT NULL DEFAULT 'holiday',
    note   text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE oncall_holidays DROP CONSTRAINT IF EXISTS oncall_holidays_kind_check;
ALTER TABLE oncall_holidays
  ADD CONSTRAINT oncall_holidays_kind_check
  CHECK (kind IN ('holiday', 'workday'));

ALTER TABLE oncall_rotations ADD COLUMN IF NOT EXISTS workdays_only boolean NOT NULL DEFAULT false;
