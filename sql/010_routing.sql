-- 010：多通道推送 + 路由 + 值班表
--
-- 原来只有一个全局飞书 webhook：P0 和 P2 发到同一个群，没有值班人，也没有按服务分流。
-- 这里补三层，职责分清：
--   alert_channels   通道（飞书 / 通用 webhook / 只记日志）
--   alert_routes     路由（按级别/服务/环境/信号类型挑通道，priority 小的先匹配，命中即停）
--   oncall_rotations 值班表（按自然日轮换，消息里带「当前值班」）
--
-- 为什么「命中即停」：一条告警同时进三个群，等于三个群都要有人判断要不要处理。
-- 要广播就配两条同优先级的通道，而不是让路由继续往下跑。

CREATE TABLE IF NOT EXISTS alert_channels (
    id          bigserial PRIMARY KEY,
    name        text NOT NULL UNIQUE,
    kind        text NOT NULL DEFAULT 'feishu',   -- feishu | webhook | log
    config      jsonb NOT NULL DEFAULT '{}'::jsonb,
    description text NOT NULL DEFAULT '',
    enabled     boolean NOT NULL DEFAULT true,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS alert_routes (
    id            bigserial PRIMARY KEY,
    name          text NOT NULL UNIQUE,
    priority      integer NOT NULL DEFAULT 100,
    matcher       jsonb NOT NULL DEFAULT '{}'::jsonb,   -- {severity:[], service, environment, signal_kind, name_contains}
    channel_names jsonb NOT NULL DEFAULT '[]'::jsonb,
    enabled       boolean NOT NULL DEFAULT true,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS oncall_rotations (
    id         bigserial PRIMARY KEY,
    name       text NOT NULL UNIQUE,
    members    jsonb NOT NULL DEFAULT '[]'::jsonb,      -- ["daming","xiaowang"]
    timezone   text NOT NULL DEFAULT 'Asia/Shanghai',
    start_date date NOT NULL DEFAULT current_date,
    enabled    boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- 一条默认路由：P0 立即进默认通道，其余走同一条（避免升级后「没配路由就没人收」）
INSERT INTO alert_routes (name, priority, matcher, channel_names)
SELECT 'default-all', 900, '{}'::jsonb, '["default"]'::jsonb
WHERE NOT EXISTS (SELECT 1 FROM alert_routes);

INSERT INTO alert_channels (name, kind, config, description)
SELECT 'default', 'feishu', '{}'::jsonb, '默认通道（用 ZEBRA_ALERT_FEISHU_WEBHOOK）'
WHERE NOT EXISTS (SELECT 1 FROM alert_channels);
