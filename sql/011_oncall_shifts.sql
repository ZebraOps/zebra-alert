-- 011：值班表从「自然日」升级为「按班次 + 交接时间 + 临时换班」
--
-- 自然日轮换解决不了三件事：
--   1) 交接不在 00:00（很多团队 09:00 交接，夜里出的事该找前一天的人）
--   2) 一天多班（白班/夜班 12 小时，或三班倒 8 小时）
--   3) 临时换班（老王今天请假，小李顶一下）——没有这个，值班表就只是个摆设
--
-- 模型：每一班持续 period_hours，从 start_date + handoff_time 起算；
--       第 N 班的当班人 = members[N % len(members)]；临时换班优先于轮换。

ALTER TABLE oncall_rotations ADD COLUMN IF NOT EXISTS period_hours integer NOT NULL DEFAULT 24;
ALTER TABLE oncall_rotations ADD COLUMN IF NOT EXISTS handoff_time text NOT NULL DEFAULT '09:00';

CREATE TABLE IF NOT EXISTS oncall_overrides (
    id             bigserial PRIMARY KEY,
    rotation_name  text NOT NULL,
    member         text NOT NULL,
    start_at       timestamptz NOT NULL,
    end_at         timestamptz NOT NULL,
    reason         text NOT NULL DEFAULT '',
    created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_oncall_overrides_window
    ON oncall_overrides (rotation_name, start_at, end_at);
