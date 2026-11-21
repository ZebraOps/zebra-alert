-- 004：探测 tick 的租约锁
-- 为什么不用 pg_advisory_lock：它是 **会话级** 的，连接归还线程池后锁仍然被那个会话持有，
-- 结果就是后续 tick 抢不到锁、返回 skipped=locked，看起来像「上一轮还没跑完」，
-- 实际是锁泄漏（实测踩到，日志里连续出现 ran:0 skipped:locked）。
-- 租约锁跟着 expires_at 走，进程挂掉也会自动过期。

CREATE TABLE IF NOT EXISTS probe_tick_lease (
    name        text PRIMARY KEY,
    holder      text NOT NULL,
    expires_at  timestamptz NOT NULL
);

INSERT INTO probe_tick_lease (name, holder, expires_at)
VALUES ('probe-tick', '', now() - interval '1 second')
ON CONFLICT (name) DO NOTHING;
