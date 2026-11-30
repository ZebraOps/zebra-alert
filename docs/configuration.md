# 配置参考（本仓库）

来源：环境变量（前缀 `ZEBRA_ALERT_`）。改完需重启。

| 变量 | 默认 | 说明 |
|---|---|---|
| `ZEBRA_ALERT_DSN` | 本机 zebra_alert | 主库 |
| `ZEBRA_ALERT_CICD_DSN` | 换 zebra_cicd | 只读关联 |
| `ZEBRA_ALERT_FEISHU_WEBHOOK` / `_SECRET` | 空 | 不配则推送落 skipped |
| `ZEBRA_ALERT_INGEST_TOKEN` | 空 | 入站令牌（配置后 ingest 需 `X-Alert-Token`） |
| `ZEBRA_ALERT_REPEAT_MIN` | 30 | 重复推送抑制窗口（分钟） |
| `ZEBRA_ALERT_ESCALATE_MIN` | 10 | P0 未确认升级 |
| `ZEBRA_ALERT_CORRELATE_HOURS` | 6 | 关联变更窗口 |
| `ZEBRA_ALERT_INTERNAL_SCHED` | 1 | 内置线程；接 ZebraJob 后置 0 |
| `ZEBRA_ALERT_TOPOLOGY_URL` | 4125/api/topology | 拓扑快照来源 |
| `ZEBRA_ALERT_SVC_USER` / `_PASSWORD` | — | 读拓扑只读服务账号 |
| `ZEBRA_ALERT_AUTOINIT` | 0 | 启动时自动建表 |
