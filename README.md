# ZebraAlert

告警接入 / 关联 / 推送。ZebraOps 家族里负责「把问题收进来、找到对的人」的那一层。

**边界**：ZebraAlert 不判断根因、不执行处置。它只做三件事——把不同来源的告警归一化、把告警挂到最近变更上、按严重度推给该收到的人。要自动处置，走 ZebraAgent 的预案与审批闭环。

---

## 一、它解决什么

| 能力 | 做法 |
|---|---|
| **D1 告警接入** | `POST /alert/api/ingest/{alertmanager\|generic\|zabbix}`，三种来源归一化成同一套字段；同指纹去重、恢复自动关闭、再触发自动 reopen |
| **D2 变更关联** | 新告警入库时只读查询 `zebra_cicd`，把最近 N 小时内同名服务的发布任务挂到 `related_changes`；关联失败不影响告警入库 |
| **D3 推送路由** | 按严重度路由（P0 立即 @所有人、P1 立即、P2 不即时推）、静默窗口、P0 未确认超时自动升级、推送结果逐条落库 |

## 二、数据模型（`sql/001_init.sql`）

| 表 | 用途 |
|---|---|
| `alert_source` | 来源（alertmanager / generic / zabbix） |
| `alerts` | 一行一个告警实例，`UNIQUE(source_id, dedupe_key)` 保证同指纹只有一行；`repeat_count` 记重复次数 |
| `alert_events` | 状态时间线：ingested / repeated / resolved / reopened / acked / silenced / notified / escalated |
| `alert_notifications` | 每条推送的结果（sent / skipped / failed + 错误原因），失败可追溯 |
| `alert_silences` | 基于标签 matcher 的静默窗口（支持正则） |
| `v_open_alerts` / `v_alert_24h` | 看板视图 |

**为什么不去重靠内存**：上游会把同一条告警每 30 秒重发一次。去重键必须落库，服务重启后仍然生效。

## 三、API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health`、`/alert/health` | 健康检查（含 DB 探活） |
| POST | `/alert/api/ingest/alertmanager` | Alertmanager webhook v4 |
| POST | `/alert/api/ingest/generic` | 通用 JSON（单条或 `{"alerts":[...]}`） |
| POST | `/alert/api/ingest/zabbix` | Zabbix 字段映射（severity 0–5 → P0/P1/P2） |
| GET | `/alert/api/alerts?status=&severity=&service=&limit=` | 列表（firing 优先） |
| GET | `/alert/api/alerts/{id}` | 详情 + 事件时间线 + 推送记录 |
| POST | `/alert/api/alerts/{id}/ack` | `{"actor":"daming"}` |
| POST | `/alert/api/alerts/{id}/silence` | `{"minutes":60,"reason":"...","actor":"..."}` |
| POST | `/alert/api/silences` | 全局静默：`{"matchers":[{"name":"service","value":"go-demo"}],"minutes":30}` |
| GET | `/alert/api/stats` | 未恢复/未确认/静默数 + 24h 按严重度统计 |
| POST | `/alert/api/escalate/run?minutes=10` | 手动跑一次升级扫描（运维/测试用） |

**入站鉴权**：配置了 `ZEBRA_ALERT_INGEST_TOKEN` 后，所有 ingest 请求必须带 `X-Alert-Token` 头。不配就是不校验（只允许本地开发）。

## 四、配置

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `ZEBRA_ALERT_DSN` | `postgresql://zebra:zebra@127.0.0.1:15432/zebra_alert` | 主库 |
| `ZEBRA_ALERT_CICD_DSN` | 同上换 `zebra_cicd` | **只读**，用于 D2 关联 |
| `ZEBRA_ALERT_FEISHU_WEBHOOK` / `_SECRET` | 空 | 不配则推送落 `skipped`，不报错 |
| `ZEBRA_ALERT_INGEST_TOKEN` | 空 | 入站令牌 |
| `ZEBRA_ALERT_REPEAT_MIN` | 30 | 同告警重复推送抑制窗口（分钟） |
| `ZEBRA_ALERT_ESCALATE_MIN` | 10 | P0 未确认多久后升级 |
| `ZEBRA_ALERT_CORRELATE_HOURS` | 6 | 关联变更的时间窗口 |
| `ZEBRA_ALERT_ROUTES` | 见 `config.py` | 严重度 → 通道路由（JSON） |
| `ZEBRA_ALERT_AUTOINIT` | 0 | 启动时自动建表 |

## 五、跑起来

```bash
# 1) 建库（一次性）
docker exec zebra-pg psql -U zebra -d postgres -c "CREATE DATABASE zebra_alert;"

# 2) 起服务（本机 4127）
export ZEBRA_ALERT_DSN="postgresql://zebra:<pwd>@127.0.0.1:15432/zebra_alert"
export ZEBRA_ALERT_CICD_DSN="postgresql://zebra:<pwd>@127.0.0.1:15432/zebra_cicd"
export ZEBRA_ALERT_AUTOINIT=1
python -m uvicorn app.main:app --host 127.0.0.1 --port 4127

# 3) 验收（16 项断言，逐条打印 PASS/FAIL）
python scripts/acceptance.py http://127.0.0.1:4127
```

单元测试（不依赖数据库）：

```bash
python -m pytest tests -q
```

## 六点五、RBAC 权限点（已登记）

`zebra_rbac.functions` 里已注册 5 个权限点，可在「权限管理 → 功能管理」里分配：

| func_id | 名称 | 方法 | URI |
|---|---|---|---|
| 296 | alert 查询 alerts | GET | `/alert/api/alerts` |
| 297 | alert 查询 alerts/{alert_id} | GET | `/alert/api/alerts/{alert_id}` |
| 298 | alert 查询 stats | GET | `/alert/api/stats` |
| 299 | alert 确认 alerts/{alert_id}/ack | POST | `/alert/api/alerts/{alert_id}/ack` |
| 300 | alert 静默 alerts/{alert_id}/silence | POST | `/alert/api/alerts/{alert_id}/silence` |

已授权：`基础设施只读`(2) 三个查询点；`基础设施运维`(3) / `基础设施高危`(4) 全部五个。
分组：`告警中心`(49, 查询类) 与 `alert:actions`(50, 变更类) —— 读写分开，便于只读角色复用。

## 六、网关接入（ZebraGateway）

网关的路由是**库驱动**的（`zebra_gateway.service_routes` / `whitelist_routes`，30s 自动重载，不用重启）：

```sql
INSERT INTO service_routes (created_at, updated_at, prefix, target, rewrite, description, enabled)
VALUES (now(), now(), '/alert', 'http://host.docker.internal:4127', '/alert', 'ZebraAlert 告警接入/查询/推送', true);

INSERT INTO whitelist_routes (created_at, updated_at, method, path, description) VALUES
  (now(), now(), 'POST', '/alert/api/ingest/*', '告警源无 JWT，靠 X-Alert-Token'),
  (now(), now(), 'GET',  '/alert/health',      'ZebraAlert 健康检查');
```

> `target` 用 `host.docker.internal` 是因为网关跑在容器里、ZebraAlert 跑在宿主上。若两者同在容器网络，改成容器名即可。

## 七、Alertmanager 接入示例

```yaml
# alertmanager.yml
receivers:
  - name: zebraalert
    webhook_configs:
      - url: https://zebra.zops.org.cn/alert/api/ingest/alertmanager
        http_config:
          headers:
            X-Alert-Token: <ZEBRA_ALERT_INGEST_TOKEN>
        send_resolved: true
route:
  receiver: zebraalert
  group_by: [alertname, service, env]
  group_wait: 10s
  repeat_interval: 4h
```

## 八、已知限制（诚实清单）

1. ~~没有后台页面~~ → **已接入**：ZebraAdmin「告警中心」（`/alerts`）有列表/筛选/详情/确认/静默，30 秒自动刷新。截图见 `ZebraAdmin/docs/evidence/alert-*.png`。
2. **推送只有飞书单通道**：钉钉/企微/邮件/webhook 转发未实现，`ZEBRA_ALERT_ROUTES` 里的非 feishu 目标会落 `skipped`。
3. **值班表/排班未实现**：升级是「再推一次同一通道」，不是「推给下一层的人」。
4. **无告警趋势与噪声统计**：只有 24h 汇总视图，没有「哪条规则最吵」的排名。
5. **D2 关联只按服务名精确匹配**：没有拓扑传播、没有相似度。服务命名不规范时命中率会低。
6. **`/alert/health` 需要服务重启后才可通过网关访问**：代码已加别名，但运行中的实例是旧进程。
7. **无批量操作**：确认/静默只能单条。
8. **在 `zebra_cicd` 上是裸 SQL 只读查询**：没有走 CICD 的 API，表结构变更需要同步改 `correlate.py`。

## 九、与其它项目的关系

```
Alertmanager / Zabbix / 自建脚本
        │  webhook（无 JWT，X-Alert-Token）
        ▼
   ZebraGateway  ──/alert──►  ZebraAlert (4127)
                                   │ 只读关联
                                   ▼
                              zebra_cicd（发布任务）
                                   │ HTTP（未来）
                                   ▼
                           ZebraAgent（预案 / 审批 / 验证 / 回滚）
```

ZebraAlert 只输出「有问题的信号 + 它可能和哪次变更有关」；**要不要动手、怎么动手，不在这里决定**。
