# 统一信号接入层设计（ZebraAlert v2 定位）

> 决策日期：2026-11-21。这份文档把 ZebraAlert 从「告警 webhook 接收器」重新定义为
> **ZebraOps 的统一信号接入层（Signal Gateway）**：把云事件、指标告警、中间件告警、日志异常
> 四类信号收敛成同一个模型，再去重、关联、分级、推送。

## 0. 一句话定位与边界

**做什么**：接收任何来源的「有问题」的信号 → 归一化成同一套字段 → 去重与抑制 → 挂到实体与变更上 → 按级别推给对的人。

**不做什么（硬边界）**：

| 不做 | 为什么 | 那谁来做 |
|---|---|---|
| 存原始指标（TSDB） | 一旦存指标，就要做长期存储、降采样、查询语言、基数治理，等于再造一个 Prometheus | Prometheus / VictoriaMetrics / 云监控 |
| 存原始日志 | 同上，且成本远高于告警 | Loki / ES / SLS |
| 存链路（trace） | 与告警的时效不匹配 | SkyWalking / Tempo |
| 判断根因 | 需要拓扑 + 历史 + 因果，属于 ZebraAgent 的活 | ZebraAgent（预案/推理） |
| 执行处置 | 需要审批、验证、回滚 | ZebraAgent 五步闭环 |

**只保留「结论」和「指向」**：告警保留的是「哪个实体、什么现象、什么时候、有多严重」，
原始数据的查询地址（dashboard / log query / trace id）以链接形式带过去，人要深挖时一键跳转。

这条边界是整个设计的地基：**接得越多，越不能把 ZebraAlert 做成数据仓库。**

## 1. 场景清单（四类源 × 典型来源 × 要处理的坑）

| # | 类别 | 典型来源 | 接入协议 | 这一类的坑 |
|---|---|---|---|---|
| S1 | **云上事件** | 阿里云云监控/事件总线、腾讯云事件总线、AWS EventBridge/CloudWatch、Cloudflare Notifications、K8s Events | CloudEvents 1.0 webhook、云厂商 HTTP 回调、EventBridge→HTTP | 幂等（同一事件重投）、乱序（恢复先到）、跨云字段完全不一致、事件与告警语义混在一起 |
| S2 | **指标告警** | Prometheus Alertmanager、VictoriaMetrics vmalert、Grafana Alerting、云监控阈值告警、Thanos Ruler | webhook（AM v4 兼容）、Grafana webhook | 同一个告警被多条 rule 命中（`group_by` 决定重复度）、`fingerprint` 有的给有的不给、resolved 可能永远不到（Alermanager 重启丢状态） |
| S3 | **中间件告警** | Kafka（Broker/Lag）、Redis（哨兵切换/内存）、MySQL/PG（连接数/复制延迟/慢查询）、RabbitMQ、Nginx/网关 | exporter→AM（间接）、Zabbix、夜莺(n9e)、自建检查脚本 | 多数经 exporter 转成 Prometheus 指标再进 AM（**已覆盖**）；但「中间件自己吐事件」的（哨兵切换、主从切换、Kafka 分区离线）是事件不是指标，得走事件通道 |
| S4 | **业务日志异常** | Loki Ruler、ES Watcher、SLS 告警、自建日志匹配器 | webhook / 定时拉取 | 日志告警天然高噪声（一次故障产生上万行）；必须做「匹配→计数→阈值」而不是「一行一告警」；要能带上样本行与查询链接 |

补充一类，不单独建通道但必须支持：**人工/脚本注入**（发版自检、演练、业务埋点自报），走 `generic`。

## 1.5 两条腿：推（被动接入）与拉（主动探测）

只做被动接入，平台的上限取决于「别人配不配告警」；只做主动探测，永远慢半拍。
两者必须共享同一套信号模型与通知链路，区别只在「信号怎么来」。

| | 推（Passive Ingest） | 拉（Active Probe） |
|---|---|---|
| 触发者 | 上游系统（AM / 云事件总线 / 日志平台） | 平台自己（调度器） |
| 入口 | `POST /alert/api/ingest/{kind}` | `probe_targets` 表 + 调度循环 |
| 优点 | 实时、上游已有规则、覆盖广 | 不依赖对方配置、能验业务可用性、能测下游依赖 |
| 缺点 | 依赖对方配得好；没配就没信号 | 自己做规则，粒度与维护成本都在自己这边 |
| 典型场景 | Prometheus 规则、云厂商事件、Loki 规则 | 对外 API 存活、端口连通、依赖探活、核心链路黑盒探测、库里数据是否在涨 |

**主动探测支持的三类执行器（S2 已完成）**：

| kind | 配置 | 判定 |
|---|---|---|
| `http` | `{url, method, expect_status, contains, headers}` | 状态码/内容断言全部通过才算 ok |
| `tcp` | `{host, port}` | 能建连才算 ok（建连耗时记入 detail） |
| `promql` | `{url, expr, mode: gt\|lt\|eq0\|eq, threshold}` | 查询结果与阈值比较；`eq0` 用于「目标是否存在」这类反向断言 |

**探测的状态机（抖动抑制是硬要求）**：

```
每次执行 → ok / fail
  fail 连续 N 次（consecutive_fail）→ 生成信号（signal_kind=probe），推 P0/P1
  期间任意一次成功 → 连败计数清零（不告警，也不恢复）
  ok 连续 M 次（consecutive_ok）→ 关闭该信号（resolved）
```

没有这条状态机，一次网络抖动就会制造「告警—恢复—告警」的抖动风暴，值班同学第一件事就是把通知关掉。

**配置驱动**：目标存在 `probe_targets` 表，`interval_s` / `timeout_s` / `severity` / 连败连胜阈值 / 实体 / 环境
全部可改，改完下一轮 tick（5 秒）生效，**不需要改代码、不需要重启**。
执行记录落 `probe_runs`（含 status_code、耗时、错误原文）——「为什么没告警」比「为什么告警」更难查，必须留证。

**调度安全**：多副本时用 `pg_try_advisory_lock` 选主，只有拿到锁的实例跑探测，避免 N 个副本同时打目标。

## 2. 统一信号模型（Signal Envelope）

所有来源归一化成这一行，字段少但每个都有用：

| 字段 | 说明 | 例 |
|---|---|---|
| `name` | 信号名（告警名/事件类型/规则名） | `HighErrorRate` / `aliyun:RDS:Failover` / `log:ORDER_TIMEOUT` |
| `signal_kind` | **信号的种类**（决定后面怎么处理） | `metric_alert` / `cloud_event` / `middleware_event` / `log_anomaly` / `probe` / `manual` |
| `severity` | 统一分级 P0/P1/P2（见 §3.2） | `P0` |
| `entity_kind` | **实体类型**（关联的锚点） | `service` / `host` / `pod` / `db` / `queue` / `cluster` / `gateway` |
| `entity_id` | 实体标识 | `go-demo` / `db-01` / `kafka-prod-3` |
| `service` / `environment` | 兼容现有变更关联（冗余但必要） | `go-demo` / `prod` |
| `summary` / `description` | 人话 | `5xx 超过 5%` |
| `labels` / `annotations` | 原始标签（保留，不解释） | `{"instance":"10.0.0.11:8080"}` |
| `source_ref` | 回源指针（dashboard/日志查询/trace） | `{"dashboard":"...","log_query":"..."}` |
| `starts_at` / `ends_at` | 生效区间 | |
| `fingerprint` | 去重键（见 §4.1） | `sha1` 32 位 |
| `dedupe_hint` | 上游显式给的去重键（优先于本地计算） | Alertmanager `fingerprint` / CloudEvents `id` |

**为什么要有 `signal_kind` 和 `entity_*`**：
- `signal_kind` 决定了「同类合并」的策略（云事件按 id 去重、日志按规则+实体窗口聚合、指标按指纹去重）——不能一套规则套所有。
- `entity_*` 是跨源关联的锚点：云上「RDS 主备切换」和指标「数据库连接数飙升」和日志「连接超时激增」，
  只有落在同一个 `entity` 上才能自动合并成一次故障，而不是三条互不相干的告警。

## 3. 归一化矩阵

### 3.1 字段映射

| 统一字段 | CloudEvents | Alertmanager | Grafana | Zabbix | 自建 generic |
|---|---|---|---|---|---|
| `name` | `type`（去前缀）或 `data.alertname` | `labels.alertname` | `labels.alertname` | `trigger` | `name` |
| `severity` | `data.severity` 或扩展 `severity` | `labels.severity` | `labels.severity` | `severity` 0–5 | `severity` |
| `entity_kind` | `subject` 的类型或 `data.entity_kind` | `labels.entity_kind`，缺省按 `service` | 同 AM | `host`→`host` | 入参 |
| `entity_id` | `subject` | `labels.instance` / `service` | 同 AM | `host` | 入参 |
| `dedupe_hint` | `id`（CloudEvents 幂等键） | `fingerprint` | `fingerprint` | 无（本地算） | `fingerprint` |
| `source_ref` | `source` + `data.url` | `generatorURL` | `panelURL` | `eventid` | 入参 |

### 3.2 统一分级（不要各源自定义）

| 级别 | 含义 | 判定 | 推送 |
|---|---|---|---|
| **P0** | 正在影响用户 / 数据风险 | `critical,fatal,emergency,page,high,error,sev0,sev1`；Zabbix 4–5；CloudEvents `severity=critical` | 立即 + @所有人 + 10 分钟未确认升级 |
| **P1** | 可能影响用户 / 需要人看 | `warning,major,medium,sev2`；Zabbix 2–3 | 立即 |
| **P2** | 趋势 / 容量 / 已知噪声 | 其余（`info,low,notice`）；Zabbix 0–1 | 不进即时推送，进摘要 |

跨源一致性靠**一张映射表**（`normalize.SEVERITY_*`），任何新来源只准往这张表加词，不准在适配器里自己判级。

### 3.3 日志类信号的额外要求

日志告警必须先聚合再入库：

```
匹配（pattern/关键字） → 窗口内计数 → 超过阈值 → 才生成一条信号
                                   ↘ 附带 sample_lines（最多 5 行）+ log_query 链接
```

一条日志一行告警的结果是：故障 10 分钟产生 3 万条，平台先被打挂。这条是硬规则。

## 4. 去重 / 幂等 / 抑制 / 聚合（四层，别混）

| 层 | 目的 | 规则 | 现在 |
|---|---|---|---|
| **L1 幂等** | 同一条信号重投不产生新行 | 有 `dedupe_hint` 用它；CloudEvents 用 `id`；否则本地指纹 | ✅ 已实现（`UNIQUE(source_id, dedupe_key)`） |
| **L2 去重** | 同一现象持续触发 → 一行 + 计数 | 指纹 = `source + name + entity + env`（大小写归一） | ✅ 已实现（`repeat_count`） |
| **L3 抑制** | 父故障压住子噪声 | 例：`db-01` 主机不可达 → 抑制该主机上所有 `service` 级告警 | ⬜ 未做（S3） |
| **L4 聚合** | 多条同源信号 → 一次故障（事件簇） | 同 `entity` + 5 分钟窗口 + 相关性 → `incident` | ⬜ 未做（S3） |

**L3/L4 是「从告警平台变成运维平台」的分水岭**：只做 L1/L2，运维还是收到一屏告警；做了 L3/L4，收到的是「订单服务出问题了，根因大概率在 db-01」这是一条。

## 5. 关联（让人少查两次）

| 关联 | 数据来源 | 价值 | 状态 |
|---|---|---|---|
| 最近变更 | `zebra_cicd.deploy_tasks`（只读） | 「是不是刚发版」——最高频的三个问题之一 | ✅ |
| 同实体的其他信号 | 本库 `alerts` | 「这个主机还有别的告警吗」 | ⬜ S3 |
| 拓扑 | `zebra_cicd` 应用/环境/K8s 对象 | 影响面：一个 Pod 挂了影响哪些服务 | ⬜ S4 |
| 历史同类 | 本库 + `zebra_rag` 复盘文档 | 「上次这个告警怎么处理的」 | ⬜ S4（交 ZebraAgent） |

## 6. 推送与升级

现状：按 severity 路由到飞书，P0 未确认 10 分钟升级（同通道再推）。

要补的三件事：
1. **值班表**：升级应该是「推给下一个人」，不是「同一个人再收一遍」。
2. **多通道**：钉钉/企微/邮件/webhook 转发、电话（P0 兜底）。
3. **静默与维护窗口对齐**：发布窗口内自动静默该应用的相关告警（与 CICD 联动），否则每次发版都被自己的告警刷屏。

## 7. 摄入工程要求（不做这些，接得越多越容易崩）

| 要求 | 做法 | 为什么 |
|---|---|---|
| 每源独立令牌 | `ingest_token` 按 source 发，令牌可单独吊销 | 一个来源泄露不该导致全平台可写 |
| 限速与背压 | 每源 QPS 上限，超限返回 429 并计数 | 故障时上游会疯狂重试，不能把库打挂 |
| 幂等返回 | 重复送达返回 200 + `action=repeated`（不报错） | 上游看到 4xx/5xx 会继续重试 |
| 丢弃可见 | `ingest_dropped` 计数 + 日志，不进静默 | 「以为接进来了其实被丢了」是最难查的故障 |
| 解析失败隔离 | 单条解析失败不影响同批其他条 | 批量 payload 里一条脏数据不能搞挂整批 |
| 时钟兜底 | `starts_at` 缺失用服务端时间，未来时间截断 | 上游时钟漂移会造成「告警在未来」 |
| 重放能力 | 原始 payload 落 `alert_raw`（可选，按源开启，7 天） | 归一化规则改错时能重放修正 |

## 8. 数据模型改动

现状（`sql/001_init.sql`）：`alert_source` / `alerts` / `alert_events` / `alert_notifications` / `alert_silences`。

本次（`sql/002_signals.sql`）：

```sql
ALTER TABLE alerts ADD COLUMN signal_kind text NOT NULL DEFAULT 'unknown';
ALTER TABLE alerts ADD COLUMN entity_kind text NOT NULL DEFAULT '';
ALTER TABLE alerts ADD COLUMN entity_id   text NOT NULL DEFAULT '';
ALTER TABLE alerts ADD COLUMN source_ref  jsonb NOT NULL DEFAULT '{}'::jsonb;
INSERT INTO alert_source (name, kind) VALUES ('cloudevents', 'cloudevents');
```

后续（S3/S4）：
- `alert_links(parent_alert_id, child_alert_id, kind)` —— 抑制与事件簇
- `alert_rules` —— 日志匹配器/抑制规则（条件 → 动作）
- `incidents(incident_id, entity, started_at, ...)` —— 事件簇（与 ZebraAgent 的 `agent_incident` 通过 id 对齐）

## 9. 分期落地与验收判据

| 期 | 内容 | 验收判据 |
|---|---|---|
| **S1（已完成）** | AM v4 / generic / Zabbix 三源 + 去重 + 变更关联 + 飞书 + 页面 | 16 项断言全过（见 `docs/evidence/`） |
| **S2（已完成）** | CloudEvents 1.0 通用入口 + `signal_kind`/`entity` 模型 + **主动探测（http/tcp/promql）** | 21 项断言全过；同一 CE `id` 重投只留一行；探测目标挂掉自动告警、恢复自动关（证据 `docs/evidence/`） |
| **S3** | 抑制（L3）+ 聚合（L4）+ 值班表 + 多通道 | 一次「db 故障」在平台上只出现 1 条事件簇（含 N 条子告警）；P0 能升级到第二个人 |
| **S4** | 云厂商原生事件（阿里云/腾讯云/Cloudflare）+ 拓扑关联 + 历史同类 | 云事件与指标告警能自动合并到同一 `entity`；告警详情能看到影响面 |

## 10. 明确不做与风险

**不做**：指标存储、日志存储、trace 存储、根因判定、自动处置、告警规则引擎（规则仍在 Prometheus/vmalert/Loki 里跑，ZebraAlert 只收结果）。

**三个真实风险**：

1. **变成「又一个告警聚合器」**：市面上已有 Alertmanager + OnCall + PagerDuty。差异点必须落在
   「关联到变更」与「能交给 AI 做处置」上，否则接得再多也只是个转发器。
2. **分级漂移**：各源自己判级 → 用户看到的 P0 每天几十条 → 分级失去意义。靠统一映射表 + 分级分布看板守。
3. **接入成本**：每加一个来源都要改代码。S3 之后应该改成「配置驱动」（映射模板存库），否则来源一多就维护不动。
