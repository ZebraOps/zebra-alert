# ZebraAlert

[English](./README.en.md) | 中文

告警接入 / 关联 / 推送。ZebraOps 家族里负责「把问题收进来、找到对的人」的那一层。

**边界**：ZebraAlert 不判断根因、不执行处置。它只做三件事——把不同来源的告警归一化、把告警挂到最近变更上、按严重度推给该收到的人。要自动处置，走 ZebraAgent 的预案与审批闭环。

<!-- zebra-platform-map: 各仓库同一份，改一处要跟着改其余 9 个 -->
> **ZebraOps 平台的一个服务。** 官网 <https://web.zops.org.cn> · 系统文档 <https://web.zops.org.cn/docs.html> · 一条命令起全套演示见 [ZebraDemo](https://gitlab.com/zebra-ops/zebraops)

| 服务 | 职责 | 端口 |
| --- | --- | --- |
| [ZebraGateway](https://gitlab.com/zebra-ops/zebra-gateway) | 唯一入口：JWT 认证、动态路由、白名单、访问日志 | 4121 |
| [ZebraRBAC](https://gitlab.com/zebra-ops/zebra-rbac) | 用户 / 部门 / 角色 / 权限点 / 菜单树 | 4122 |
| [ZebraCICD](https://gitlab.com/zebra-ops/zebra-cicd) | 应用、构建、发布、K8s 集群与主机 | 4123 |
| [ZebraRAG](https://gitlab.com/zebra-ops/zebra-rag) | 知识库、切片、检索、评测 | 4124 |
| [ZebraAgent](https://gitlab.com/zebra-ops/zebra-agent) | 智能体、MCP 工具面、小马助手 | 4125 |
| [**ZebraAlert**](https://gitlab.com/zebra-ops/zebraalert) | 告警接入、归一、降噪、值班、事件 | 4127 |
| [ZebraJob](https://gitlab.com/zebra-ops/zebrajob) | 调度内核、多步编排、审批、重试 | 4128 |
| [ZebraAdmin](https://gitlab.com/zebra-ops/zebra-admin) | 控制台（React，唯一前端） | 4120 |
| [ZebraWeb](https://gitlab.com/zebra-ops/zebraweb) | 官网（静态单页，双语） | 5173 |
| [ZebraDemo](https://gitlab.com/zebra-ops/zebraops) | 演示栈编排 + 项目总览 | 8080 |

## 📊 模块概览

| 模块 | 内容 | 入口 |
|---|---|---|
| 信号接入 | Alertmanager / Zabbix / CloudEvents / 通用 HTTP / **字段映射模板** | `POST /alert/api/ingest/*`、`/alert/api/ingest/map/{name}` |
| 主动探测 | http / tcp / promql，配置驱动 + 连败连胜状态机 | `/alert/api/probes` |
| 信号治理 | 归一化 → 去重（含实体指纹）→ 静默 → **抖动抑制** → **父压子抑制** | 内部管线 |
| 关联 | 最近变更（zebra_cicd）+ **拓扑影响面快照**（agent_api） | 新触发时计算 |
| 推送 | 分级路由、P0 未确认升级、**每日摘要**（P2 + 抖动） | `/alert/api/digest/send` |
| 值班 | **通道 / 路由 / 值班表**（日·周·月周期、日历改班、临时换班、改班通知、冲突拒绝） | `/alert/api/channels`、`/routes`、`/oncall` |
| 度量 | 质量度量（MTTA/MTTR/抑制率/抖动率）+ **按小时趋势** + **通道健康度** | `/alert/api/metrics`、`/metrics/series`、`/channels/health` |
| 决策 | **处置预案绑定**（匹配 + 冷却，只点火不执行） | `/alert/api/playbooks` |
| 数据 | 告警 / 事件 / 推送记录 / 探测 / 预案 / 映射 / 影响面快照 | PG `zebra_alert` |

端口 4127；经网关 `/alert` 暴露。边界不变：**不存指标、不存日志、不存 trace、不判根因、不执行处置、不存拓扑**。



---

## ❓ 它解决什么

| 能力 | 做法 |
|---|---|
| **D1 告警接入** | `POST /alert/api/ingest/{alertmanager\|generic\|zabbix}`，三种来源归一化成同一套字段；同指纹去重、恢复自动关闭、再触发自动 reopen |
| **D2 变更关联** | 新告警入库时只读查询 `zebra_cicd`，把最近 N 小时内同名服务的发布任务挂到 `related_changes`；关联失败不影响告警入库 |
| **D3 推送路由** | 按严重度路由（P0 立即 @所有人、P1 立即、P2 不即时推）、静默窗口、P0 未确认超时自动升级、推送结果逐条落库 |
| **S2 多源接入** | CloudEvents 1.0 通用入口（云事件总线）、`signal_kind` + `entity` 统一模型、中间件事件与日志异常识别 |
| **S2.5 主动探测** | http / tcp / promql 三类执行器，配置驱动、连败/连胜状态机、执行记录可查 |

## 🗄️ 数据模型

| 表 | 用途 |
|---|---|
| `alert_source` | 来源（alertmanager / generic / zabbix） |
| `alerts` | 一行一个告警实例，`UNIQUE(source_id, dedupe_key)` 保证同指纹只有一行；`repeat_count` 记重复次数 |
| `alert_events` | 状态时间线：ingested / repeated / resolved / reopened / acked / silenced / notified / escalated |
| `alert_notifications` | 每条推送的结果（sent / skipped / failed + 错误原因），失败可追溯 |
| `alert_silences` | 基于标签 matcher 的静默窗口（支持正则） |
| `v_open_alerts` / `v_alert_24h` | 看板视图 |

**为什么不去重靠内存**：上游会把同一条告警每 30 秒重发一次。去重键必须落库，服务重启后仍然生效。

## 🔌 API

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
| POST | `/alert/api/escalate/run?minutes=10` | 跑一次升级扫描（也由 ZebraJob 定时调用） |
| POST | `/alert/api/probes/tick` | 执行一轮到期探测（由 ZebraJob 每 5s 调用） |
| POST | `/alert/api/maintenance/prune?days=30` | 清理已恢复告警/事件/通知/探测记录（数据 TTL） |
| POST | `/alert/api/ingest/cloudevents` | CloudEvents 1.0（云事件总线统一格式，按 CE `id` 幂等） |
| GET/POST | `/alert/api/probes` | 探测目标列表 / 新建 |
| PATCH/DELETE | `/alert/api/probes/{id}` | 修改 / 删除（改完下一轮 tick 生效，不用重启） |
| POST | `/alert/api/probes/{id}/run` | 立即执行一次（调试用，不走调度） |
| GET | `/alert/api/probes/{id}/runs?limit=20` | 执行记录（`为什么没告警`的证据） |

**入站鉴权**：配置了 `ZEBRA_ALERT_INGEST_TOKEN` 后，所有 ingest 请求必须带 `X-Alert-Token` 头。不配就是不校验（只允许本地开发）。

## ⚙️ 配置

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
| `ZEBRA_ALERT_INTERNAL_SCHED` | 1 | 内置线程调度（探测/升级）。接 ZebraJob 后置 **0**，改由 `POST /alert/api/probes/tick` 与 `/escalate/run` 驱动 |

## 🚀 跑起来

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

## 🔐 RBAC 权限点（已登记）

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

## 📜 告警 → 处置编排（playbook）

把「哪条告警该跑哪个预案」绑起来。ZebraAlert 只负责**点火**，执行/审批/验证/回滚全在 ZebraJob。

```bash
# 1) 先有一条编排（ZebraJob 里已建好 runbook-p0-demo）
# 2) 绑定规则
curl -X POST localhost:4127/alert/api/playbooks -H 'Content-Type: application/json' -d '{
  "name": "p0-go-demo-cleanup",
  "match": {"severity": ["P0"], "service": "go-demo"},
  "job_name": "runbook-p0-demo",
  "cooldown_minutes": 30
}'
```

| 字段 | 说明 |
|---|---|
| `match` | `severity`（可数组）/ `service` / `signal_kind` / `name_contains` / `environment`，全部为 AND |
| `job_name` | ZebraJob 里的任务名（调用 `POST /job/api/jobs/by-name/{name}/run`） |
| `cooldown_minutes` | 冷却窗口。一次故障会持续重发，没有冷却会把预案跑成风暴 |

**只在 `ingested` / `reopened` 时点火**，`repeated` 不触发。触发结果落 `alert_playbook_runs`（triggered / skipped_cooldown / failed），失败不影响告警入库。

完整链路：

```
P0 告警入库 → playbook 匹配 → ZebraJob 启动编排
                → 第 1 步查影响面 → 第 2 步【人工审批挂起】
                → 批准后继续 → 第 3 步执行并验证 → 记录留痕
```

实测证据：`docs/evidence/playbook-2026-11-21.txt`。

## 📡 多通道推送 + 路由 + 值班表

原来只有一个全局飞书 webhook：P0 和 P2 发同一个群，没有值班人，也不能按服务分流。
现在拆成三层，职责不混：

| 层 | 表 | 作用 |
|---|---|---|
| 通道 | `alert_channels` | 发到哪：`feishu` / `webhook`（通用 POST）/ `log`（只落库，验证路由用） |
| 路由 | `alert_routes` | 哪类告警走哪个通道：级别 / 服务 / 环境 / 名称包含，**priority 小的先匹配，命中即停** |
| 值班 | `oncall_rotations` | 现在是谁：按自然日轮换，写进消息正文 |

实测（本地 webhook 接收器）：

```
preview P0+pg  -> 命中 p0-critical → ops-webhook · 值班 大明
preview P2+api -> 命中 default-all → default      · 值班 大明

P0 告警入库 -> push: [('ops-webhook','sent', route='p0-critical', oncall='大明')]
收到的消息：
  🔴 P0 告警｜pg / prod
  P0RoutingDemo · PG 主库连接数打满
  首次 11-22 21:35 · 重复 1 次 · 编号 #47
  当前值班：大明（default）
```

### 值班表：班次轮换 + 临时换班

自然日轮换解决不了三件事，所以补了班次模型：

| 需求 | 参数 |
|---|---|
| 交接不在 00:00（夜里出的事该找前一天的人） | `handoff_time`（默认 09:00，本地时区） |
| 一天多班 | `period_hours`：24=每天一换 / 12=白夜两班 / 8=三班倒 |
| 临时换班（请假、顶班） | `oncall_overrides`（时间段 + 顶班人 + 原因） |

规则：**先算班次轮换，再让换班覆盖它**——请假是例外，不能让轮换反过来覆盖请假的安排。

实测（12 小时两班倒，09:00 交接）：

```
GET /alert/api/oncall -> 现在谁 = 小王（shift 5）
班次窗口：2026-11-22T21:00 → 2026-11-23T09:00

POST /alert/api/oncall/overrides（替班老李，2 小时）
GET  /alert/api/oncall -> 现在谁 = 替班老李（override=true，reason=老王请假）
P0 告警推送 -> webhook 正文：当前值班：替班老李（default）
```

### 轮换周期：小时 / 日 / 周 / 月

`period_unit` ∈ `hour | day | week | month`，`period_count` 是「每几个单位换一班」。

```
PUT /alert/api/oncall {name, members, start_date, handoff_time,
                       period_unit:'week', period_count:1}
```

- **月用自然月加法**：2027-01-31 加一月 = 2027-02-28，不是「加 30 天」。按固定小时数排月会在跨月处漂一天，整月值班人都错。
- **交接时刻不等于 00:00**：交接定在 09:00 时，周界也在 09:00 切。
- **老数据兼容**：只有 `period_hours` 的记录按能被 168/24 整除降级成 week/day，否则仍按 hour（12 小时两班倒继续可用）。

### 值班日历（日 / 周 / 月）

`GET /alert/api/oncall/calendar?rotation=<名字>&start=YYYY-MM-DD&end=YYYY-MM-DD`
把每个班次铺到日期上，前端日/周/月三个维度共用这一份数据。

改班不用改轮换配置——直接把某天或某一班指给人：

```
PUT /alert/api/oncall/assign {rotation_name, date:'2026-11-26', member:'老王'}   # 改整天的班
PUT /alert/api/oncall/assign {rotation_name, member:'小张', start_at, end_at}    # 只改某一班
```

两个关键语义：

1. **「改某天的班」= 改这一天开出的班次，不是 00:00-24:00。**
   09:00 交接、12h 两班倒时，26 号的班是 `26 09:00 → 27 09:00`；若按自然日覆盖，会把 25 号的夜班一起换掉。
2. **先清再写。** 改班时删掉与该时段重叠的旧换班记录，避免两条覆盖互相打架。

日历里每条班次都带 `origin_start`（这一班真正的开始时刻），跨夜班次靠它判断属于哪天——
周/月只显示当天开始的班，日视图把前一日延续的班次标出来。

#### 改班之后一定要通知到人

改班不通知，等于这次改班没发生——当事人照旧不来，事后只能靠翻日历发现。

```
PUT /alert/api/oncall/assign  → 200
{"override": {...}, "removed": 1,
 "notified": [{"channel": "ops-webhook", "ok": true},
              {"channel": "default", "ok": false, "error": "no webhook configured"}]}
```

消息正文长这样：

```
🗓 值班变更 | default
通知测试 值 12-13 09:00 → 12-14 09:00
原因：日历上直接改班
```

两个边界：

- **推送失败不回滚改班**。改班是事实，推送是告知；因为群机器人挂了让人白改一遍是本末倒置（失败只记日志）。
- **走的是通道层，不是告警路由**。改班不是告警，不该触发告警的分级/抑制/点火逻辑。

#### 换班冲突默认拒绝（409）

同一时段存在两条换班记录时，「现在谁值班」取决于查询顺序——这种错没人会主动发现，
所以写入口直接拦：

```
POST /alert/api/oncall/overrides（与已有换班重叠）
→ 409 该时段已有换班：通知测试 12-12 09:00 → 12-13 09:00（日历上直接改班）
```

判定是左闭右开：首尾相接（`…→ 09:00` 接 `09:00 → …`）不算冲突。
日历上改班走的是「先清再写」（`allow_conflict=True`），所以点一格不会卡在冲突上。

三个刻意的取舍：

1. **命中即停，不叠加**。一条告警同时进三个群，等于三个群都要重新判断要不要处理。
   需要广播就在一条路由里配多个通道。
2. **路由全不命中时退回默认通道**。宁可发到一个保底的地方，也不要因为「路由没配」让人彻底收不到。
3. **`kind=log` 通道**。配路由最怕「以为配上了其实没命中」，用 log 通道验证可以不打扰任何人。

页面：`通知路由`（`/notification`）三个页签；路由页签带「试：P0+pg」「试：P2+api」直接显示
命中哪条路由、发给谁、今天谁值班。

#### 工作日 / 节假日：周末也要有人

自然日轮换的问题是**周末和春节照常换人**——而「今天没人值班」比「换错人」更危险。
所以加了两样东西：

```
PUT /alert/api/oncall {..., workdays_only: true}     # 只在工作日交接
PUT /alert/api/oncall/holidays {day:'2026-10-01', name:'国庆', kind:'holiday'}
PUT /alert/api/oncall/holidays {day:'2026-10-11', name:'补班', kind:'workday'}
```

规则：

- **非工作日由上一个工作日的人继续值**，不是「今天无人」。周末出的事仍然找得到人。
- **调休上班（`kind=workday`）按工作日算。** 只按 weekday 判断会把「周六补班」当休息日，
  于是周六不交接、整条值班表错位一天。
- **只对「日」周期生效。** 周/月轮换的语义是「这周/这月归谁」，把周末剔掉会让「一周」变成 5 天。

日历接口每天多带 `working_day` / `day_kind` / `holiday`，页面把非工作日淡化标「休」、
调休标「班」，跨周末的班次显示成一个连续区间。

#### 值班 @ 到人（不然只是正文里写了个名字）

飞书 @ 人需要 `open_id`，而值班表里存的是名字。所以有了 `contact_bindings`：

```
PUT /alert/api/contacts {name:'大明', channel:'feishu', external_id:'ou_xxxxxxxx'}
GET /alert/api/contacts/lookup?name=大明   -> {bound:true, external_id:'ou_...'}
```

推送时按 `(值班人, 通道类型)` 查绑定，命中就在正文前注入飞书 @ 标签：

```
<at user_id="all">所有人</at> <at user_id="ou_xxxxxxxx">大明</at> 🔴 **P0 告警**｜pg / prod
```

三条规则：

- **只有 `kind=feishu` 注入 `<at>`**：webhook/企微/钉钉是另一种语法，混进去就是明文乱码。
- **查不到绑定就不 @**，只发纯文本——宁可没叫醒，也不要 @ 错人。
- **P0 仍然 @所有人**，单人 @ 是额外的，不是替代。

#### 通道健康度（谁在裸奔）

`GET /alert/api/channels/health?hours=24`，按通道给出 `sent / failed / skipped / success_rate / last_error`。

口径必须写清楚，否则会误判：

- **`success_rate` 只算 sent / failed**。`skipped` 是静默、冷却、抖动抑制——那是策略生效，
  不是通道坏了。把 skipped 算进分母，「降噪做得好」会显示成「通道不健康」。
- 全是 skipped 的通道 `success_rate = null`（页面显示「无投递」），不显示成 0%。
- 值班变更推送也落这张表（`alert_id` 为空、`kind='shift'`）——只统计告警推送的话，
  值班那条链路挂了永远看不见。

实测（本机）：`default 0/1 失败（no webhook configured）`、`ops-webhook 6/6 100%`、
`feishu / route 全是 skipped → 无投递`。

## ✅ 批量确认 / 批量静默

一次故障常常连带几十条从属告警。逐条点「确认」的结果不是效率低，是**没人点**——
MTTA 长期为 0 就是这件事的直接证据。

```
POST /alert/api/alerts/ack-batch      {ids:[...], actor}      # 单次 ≤200
POST /alert/api/alerts/silence-batch?minutes=60&reason=...   {ids:[...], actor}
→ {ok:true, updated:[38,39,40], missing:[]}
```

三个刻意的边界：

1. **单次上限 200 条。** 真要「全选确认」三千条，等于把告警系统关掉；那说明该去收敛规则，
   而不是批量点确认。
2. **已恢复的告警不可勾选。** 确认动作只对「还在响」的有意义，给已完成的事情签字是自欺。
3. **静默 ≠ 确认。** 静默只停推送、不改状态，恢复通知仍会发；确认才是「我看到了」。
   两者在事件流里分别是 `silenced` / `acked`，批量执行的带 `payload.batch=true`。

接口返回 `missing`（刚才不存在、没改到的 id）而不是整体报错——批量操作里最常见的情况就是
「列表是 10 秒前刷的」，得让调用方知道哪几条没生效。

## 🧩 字段映射模板（新接一个源 ≤ 30 分钟）

接入新来源不该改代码。三步，全程配置：

```bash
# 1) 建模板（同名覆盖，可反复调整）
curl -X PUT /alert/api/mappings -d '{
  "name": "datadog",
  "mapping": {
    "items_path": "data.alerts",
    "fields": {
      "name": "alertName|name",
      "severity": "level|severity",
      "service": "labels.service|service",
      "environment": "labels.env",
      "entity_id": "labels.instance",
      "status": "status"
    },
    "labels_path": "labels",
    "severity_map": {"critical": "P0", "warning": "P1"},
    "defaults": {"severity": "P2"}
  }
}'

# 2) 用真实样本试映射（不落库、不推送）
curl -X POST /alert/api/mappings/datadog/test -d @sample.json

# 3) 让该源往模板地址发
curl -X POST /alert/api/ingest/map/datadog -d @sample.json
```

路径语法故意做得很小：`a.b.c` 取嵌套，`|` 表示候选。**不引入 JSONPath 引擎**——
引入之后模板会变成一门小语言，而它只需要解决「字段名不一样」这一个问题。

模板只描述怎么读字段，**不做判断**：实体推断、指纹、去重、抑制仍走统一管线。
否则每个源一套规则，等于把平台拆成 N 个半成品。

三个刻意的行为：

| 行为 | 理由 |
|---|---|
| 没有 `name` 的条目直接丢弃 | 无名告警无法去重，接进来只会制造噪声 |
| 状态只有 `resolved/ok/recovered/closed/恢复` 才算恢复 | 其余一律 firing——漏报比误报危险 |
| 试映射前自动保存模板 | 否则「测的是没保存的配置」，上线后行为不一致 |

页面：`接入映射`（`/mappings`）——列表 + 抽屉里的 JSON 编辑器 + 真实样本 + 试映射结果表。

## 🕸️ 告警 ↔ 拓扑关联（影响面）

一条 PostgreSQL 告警，值班最想知道的是「谁会被影响」。这层关系来自平台拓扑
（agent_api `/api/topology`），**ZebraAlert 不存拓扑**，只存「这次算出来的快照」。

| 项 | 说明 |
|---|---|
| 数据来源 | `ZEBRA_ALERT_TOPOLOGY_URL`（默认 `http://127.0.0.1:4125/api/topology`） |
| 身份 | 只读服务账号 `ZEBRA_ALERT_SVC_USER` / `ZEBRA_ALERT_SVC_PASSWORD`，token 缓存 20 分钟 |
| 缓存 | 拓扑快照 5 分钟（`ZEBRA_ALERT_TOPOLOGY_TTL`） |
| 存储 | `alerts.related_topology`（jsonb 快照） |
| 计算时机 | 新触发时算一次；重复/恢复不重算 |

边方向是「调用方向」（a→b 表示 a 调 b），所以：

- **受影响** = 能到达它的节点（调用它的）→ `affected_direct`（直接）/ `affected`（传递）
- **它依赖谁** = 它能到达的节点 → `depends_on`

实测：

```
service=pg  → node=pg(PostgreSQL) state=down
  direct   : 控制面、ZebraCICD、ZebraRAG、ZebraRBAC
  transitive: 11 个节点（控制面 › Cloudflare › … › 小马）
  depends  : 无（数据库不再依赖别人）
service=gw  → 6 个受影响
service=api → 5 个受影响
```

**为什么存快照而不是每次现查**：事后复盘要看「当时的影响面」，现查得到的是今天
（可能已重构）的拓扑；另外告警高峰期不能让每条告警都阻塞在一次拓扑查询上。

**匹配不上就不显示**：`service` 对不上任何节点时返回空，并在页面写明「影响面未知时
不要凭空推断」——猜错方向比不显示更耽误事。

## 🧯 父告警抑制子告警

一台宿主机挂了，它下面的 pod、服务、探针会同时炸出几十条。值班要的不是 60 条
「各自都在报」，而是 1 条「这个节点挂了，连带 59 条」。

| 角色 | 判定 |
|---|---|
| 父 | `entity_kind ∈ {host, node, cluster}` 且 firing |
| 子 | `labels.host / labels.node` 等于父的 `entity_id`，且实体不同 |

三条行为：

1. **子告警不丢弃，只标 `suppressed_by`**：仍然入库、可查、可关联变更，只是不单独推送。
2. **父恢复后自动释放**，仍然 firing 的子告警会重新推一次——那才是真正要处理的那条。
3. **没有标签就不抑制**：误抑制会让人漏掉真故障，比多推几条严重得多。

实测（三个场景）：

```
A 父先到：NodeDown(node-4) → PodCrash(node-4,pod=a-1)   suppressed_by=27 ✅
B 子先到：PodCrash(node-5) → 随后 NodeDown(node-5)      suppressed_by=30 ✅（父到达时补压）
C 父恢复：NodeDown(node-5) resolved → 子释放            suppressed_by=NULL ✅ 并重新推送
```

A/B 两个方向都必须支持：真实故障里 pod 先报、节点后报很常见，只做「父先到」等于
漏掉一半场景。

### 顺带修掉的一个隐患

通用摄入的指纹原本是 `name + service + environment`——**不含实体**。于是
两台机器同时报 `NodeDown` 会被合并成同一条，`node-2 挂了` 直接覆盖 `node-1 挂了`，
连带整条抑制关系都是错的（实测复现）。现在指纹带上 `entity_kind:entity_id`。

## 🔕 抖动抑制与每日摘要

**抖动（flapping）**：同一条告警在 30 分钟内「恢复 → 再触发」≥3 次，标记 `flapping`。

| 行为 | 说明 |
|---|---|
| 停止立即推送 | 记录 `skipped / flapping`，不再打扰值班 |
| 恢复事件仍推 | 「好了」这个信息有价值，且不会刷屏 |
| 进每日摘要 | 摘要里单独成组，提示「建议修规则，不是逐条处理」 |
| 自然消退 | 30 分钟内不再翻转，计数从 1 重新开始 |

**每日摘要**：`POST /alert/api/digest/send?hours=24[&dry=1]`，把 P2 与抖动告警合成一条消息。
由 ZebraJob 的 `alert.digest-daily`（每天 09:00）驱动；`dry=1` 只返回文本不发送，便于排障。

实测输出：

```
📋 告警摘要（近 24 小时）：抖动 1 条 · P2 1 条
__抖动（建议修规则，不是逐条处理）__
- flap-svc/prod FlapDemoRule：翻转 3 次，重复 4 次
__P2（趋势/容量类）__
- zebrajob/- JobFailed: approval-demo：重复 1 次
```

**为什么必须做这一层**：一条规则反复响，值班的第一反应是关通知；关了之后，
真正的故障也一起被静音——这是运维里最常见的事故链。抖动治理的目标不是「少推几条」，
而是「让人还有动力看通知」。

## 🛰️ 主动探测（拉）

被动接入依赖「别人配了告警」。主动探测是第二条腿：平台自己按间隔去查，适合对外 API 存活、
端口连通、依赖探活、核心链路黑盒、库里的数据是否在涨。

| kind | config | 判定 |
|---|---|---|
| `http` | `{url, method, expect_status, contains, headers}` | 状态码与内容断言全过才 ok |
| `tcp` | `{host, port}` | 能建连才 ok |
| `promql` | `{url, expr, mode: gt\|lt\|eq0\|eq, threshold}` | 结果与阈值比较，`eq0` 用于「目标存在性」反向断言 |

```bash
# 建一个 TCP 探活目标：每 5 秒一次，连续 2 次失败才告警
curl -X POST localhost:4127/alert/api/probes -H 'Content-Type: application/json' -d '{
  "name": "order-api-tcp", "kind": "tcp",
  "config": {"host": "10.0.0.21", "port": 8080},
  "interval_s": 5, "timeout_s": 2, "severity": "P1",
  "consecutive_fail": 2, "consecutive_ok": 1,
  "entity_kind": "service", "entity_id": "order-api", "environment": "prod"
}'
```

**状态机**：连续 `consecutive_fail` 次失败才发信号；连续 `consecutive_ok` 次成功才恢复。
单次波动只改连败计数，不产生告警也不关闭告警——没有这条，网络抖一下就是一轮告警风暴。

**多副本安全**：调度用 `pg_try_advisory_lock` 选主，只有拿到锁的实例真正执行探测。

探测产生的信号 `signal_kind=probe`，与被动接入**共用同一套**去重、静默、变更关联、升级和推送。

## 🚪 网关接入（ZebraGateway）

网关的路由是**库驱动**的（`zebra_gateway.service_routes` / `whitelist_routes`，30s 自动重载，不用重启）：

```sql
INSERT INTO service_routes (created_at, updated_at, prefix, target, rewrite, description, enabled)
VALUES (now(), now(), '/alert', 'http://host.docker.internal:4127', '/alert', 'ZebraAlert 告警接入/查询/推送', true);

INSERT INTO whitelist_routes (created_at, updated_at, method, path, description) VALUES
  (now(), now(), 'POST', '/alert/api/ingest/*', '告警源无 JWT，靠 X-Alert-Token'),
  (now(), now(), 'GET',  '/alert/health',      'ZebraAlert 健康检查');
```

> `target` 用 `host.docker.internal` 是因为网关跑在容器里、ZebraAlert 跑在宿主上。若两者同在容器网络，改成容器名即可。

## 📨 Alertmanager 接入示例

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

## 📦 事件聚合（L4）

一次数据库故障会带出 20 条告警（复制延迟、连接数、慢查询、上游 5xx）。值班的人要自己
在脑子里把这 20 条拼成一件事，这是最耗时的部分。事件层让「现在有几件事」一眼可见。

```
GET  /alert/api/incidents?status=open    # 进行中事件（含成员告警）
POST /alert/api/incidents/{id}/close     # 人工关闭（成员告警不受影响）
POST /alert/api/incidents/backfill       # 把还在 firing 的老告警补进事件
```

规则写死，不做可配置 DSL：

- **聚合键 = `service|environment`**。没服务名的告警**不聚合**——聚成一坨「其他」反而把问题藏起来。
- **30 分钟窗口**：同键新告警归入最近还开着的事件；超窗口开新事件。
- **事件级别取成员最坏**；成员全恢复 → 事件自动关闭（`closed_by=auto`）。
- **只追加，不移动**：一条告警归属哪个事件，事后不该被改写。

## 🔬 真实 Alertmanager 联调

`scripts/am_smoke.py` 让真的 Alertmanager（不是手搓 payload）跑完整生命周期：
firing → repeat → resolved。前置是一个 AM 容器，receiver 指向
`/alert/api/ingest/alertmanager` 且 `send_resolved: true`。

它证明的是三件手搓 payload 证明不了的事：字段映射、repeat 计为 `repeated` 而不是新告警、
resolved 关掉原行而不是新建一条「出生即恢复」的记录。

## 📌 已知限制（诚实清单）

这份清单只写**现在还成立**的。已经做掉的（值班表 / 工作日节假日 / @ 到人 /
通道健康度 / 批量确认静默 / 噪声排名 / 父压子 / 拓扑影响面 / 字段映射）在本文其余章节里。

1. **节假日仍要人工维护**：没有接放假通知的同步。支持按区间**批量导入**（一次写一整段，可跳过周末），
   但漏录的国庆仍会被当成普通工作日正常换人。
2. **@ 到人要人工填 open_id**：没有飞书通讯录拉取（需要 app_id/secret + 通讯录权限）。
   而且**绑定失效是静默的**——人换了 open_id，推送会退回纯文本，通道健康度看不出来（消息仍然"成功"）。
3. **@ 语法只做了飞书**：企微 `@userid`、钉钉 `@手机号` 未实现，表结构（`channel` 字段）已预留。
4. **换班冲突只做单条时段重叠检测**：冲突时可显式「替换」（删掉重叠记录再写），
   但没有「导入一整段排班时的批量校验」。
5. **D2 关联只按服务名精确匹配**：命名不规范时命中率低（拓扑影响面是另一条路径，已做）。
6. **在 `zebra_cicd` 上是裸 SQL 只读查询**：没走 CICD API，表结构变更要同步改 `correlate.py`。
7. **探测执行器只有 http/tcp/promql**：没有 SNMP/JMX/SQL 断言/Kafka lag 直查。
8. **事件只按 `service|environment` 聚合**：命名不规范时同一故障会拆成多个事件；不按拓扑聚合是有意的（拓扑会变，事件要稳定）。
9. **审批记录不归这里管**：`job_approvals` 在 ZebraJob，回收由它的 TTL 任务负责（90 天）；本服务没有任何写审批表的路径。

## 🔗 与其它项目的关系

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

## 📄 License

[Apache-2.0](./LICENSE)，署名见 [NOTICE](./NOTICE)。
