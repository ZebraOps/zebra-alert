# 数据模型（本仓库）

所属库：`zebra_alert`。迁移方式：Alembic（由原 `sql/*.sql` 转换的基线迁移）。

## 表

| 分类 | 表 |
|---|---|
| 告警 | `alert_source`、`alerts`、`alert_events`、`alert_notifications`、`alert_silences` |
| 探测 | `probe_targets`、`probe_runs`、`probe_tick_lease` |
| 预案/映射 | `alert_playbooks`、`alert_playbook_runs`、`alert_source_mappings` |
| 推送/路由/值班 | `alert_channels`、`alert_routes`、`oncall_rotations`、`oncall_overrides`、`oncall_holidays`、`contact_bindings` |
| 事件聚合 | `alert_incidents` |

## 要点

- `alerts` 有 `UNIQUE(source_id, dedupe_key)`（去重键含实体指纹），存 `related_changes` / `related_topology` 快照。
- 状态时间线全部落 `alert_events`；推送结果逐条落 `alert_notifications`。
- 只读关联 `zebra_cicd`（裸 SQL）取最近变更。


> 平台级数据模型汇总见 `zebra-ops/docs/data-model.md`。
