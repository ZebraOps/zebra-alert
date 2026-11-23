-- 015：联系人绑定（值班人 → 各通道的外部 ID）
--
-- 值班表里存的是名字（「大明」），飞书 @ 人需要 open_id（ou_xxx）。
-- 没有这张表，推送正文只能写「当前值班：大明」——人不会被叫醒，值班表就只是张表。
--
-- 设计取舍：
--   * 按 (name, channel) 唯一：同一个人在飞书有 open_id、在企业微信有 userid
--   * external_id 是通道侧的原样 ID，平台不解析（飞书 open_id / 企微 userid / 钉钉 userId）
--   * 名字对不上时**不猜**：宁可只发纯文本，也不要 @ 错人
CREATE TABLE IF NOT EXISTS contact_bindings (
    id          bigserial PRIMARY KEY,
    name        text NOT NULL,
    channel     text NOT NULL DEFAULT 'feishu',
    external_id text NOT NULL,
    note        text NOT NULL DEFAULT '',
    enabled     boolean NOT NULL DEFAULT true,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (name, channel)
);

CREATE INDEX IF NOT EXISTS idx_contact_bindings_name ON contact_bindings (name, enabled);
