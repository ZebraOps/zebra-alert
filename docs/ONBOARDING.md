# 接入一个新告警源

两种做法，都在 Admin 的「告警处置 → 接入映射」里：

| 做法 | 适合 | 用时 |
|---|---|---|
| **接入向导**（推荐） | 任何有 JSON 样例的源 | 2–3 分钟 |
| 手写模板 | 字段结构特殊、需要精确控制 | 10–30 分钟 |

## 向导怎么走

1. **选来源** —— Prometheus/Alertmanager、飞书告警机器人、通用 webhook。选哪个只决定预填的样例，
   推断逻辑对三者是同一套。
2. **贴样例并推断** —— 粘一条**真实**告警（不是照着文档编的），点「推断字段」。系统按样例里实际出现的
   键名推断告警名、级别、服务、环境、实体、摘要，并生成级别对照表（`critical → P0` 这种）。
   有拿不准的地方会直接列出来，比如「样例里只出现了一个级别」。
3. **试跑并保存** —— 用这份还没保存的草案翻译样例，看会生成什么告警；确认无误再保存，
   拿到接入地址 `/alert/api/ingest/map/<模板名>`。

**推断是规则引擎，不是模型。** 告警接入不能依赖模型可用性：规则能覆盖 `alertname` / `severity` /
`labels.service` 这类行业共识，覆盖不了的由人改两下。想精确控制时可以展开「高级：直接改映射 JSON」。

## 保存之后

1. 让告警源往 `/alert/api/ingest/map/<模板名>` 发原生 payload；配了 token 的模板要带 `X-Alert-Token`。
2. 去「通知路由」建一条路由（按服务 / 级别 / 环境选通道），否则告警只会入库不推送。
3. 去「值班表」确认当前值班人和联系人绑定，`@` 才落得到人。

## 接口

```http
POST /alert/api/mappings/infer     # {source_kind, sample} → {draft, found, warnings, item_count}
POST /alert/api/mappings/preview   # {mapping, sample}   → {count, normalized, note}
PUT  /alert/api/mappings           # {name, description, mapping} 落库
POST /alert/api/ingest/map/{name}  # 源端入口，原生 payload
```

`infer` 与 `preview` **都不落库**：向导中途退出不会留下半成品模板。`preview` 收的就是待保存的
mapping 对象，和运行时 `ingest/map` 走的是同一条翻译链路（`mapping.to_generic_items` →
`normalize.normalize_generic`），所以「预览看到的」与「上线后的」是同一份结果。

## 映射结构

```json
{
  "items_path": "alerts",
  "fields": {
    "name": "labels.alertname",
    "severity": "labels.severity",
    "service": "labels.service",
    "environment": "labels.env",
    "status": "status",
    "summary": "annotations.summary",
    "entity_id": "labels.instance"
  },
  "labels_path": "labels",
  "severity_map": { "critical": "P0", "warning": "P1" },
  "defaults": { "severity": "P2" }
}
```

- 路径 `a.b.c`，多个候选用 `|` 分隔，取第一个取得到的。
- 只做翻译：实体推断、指纹、去重、抑制仍由 `normalize` / `signals` 统一处理，不要在模板里另写一套。
- 没有 `name` 的条目会被丢弃（无法去重）；没有 `severity` 时全部按 P2，`defaults` 可覆盖。

## 已知边界

- **单条样例只能推出样例里出现过的级别**。若源里还有 `critical` 之外的级别，补全 `severity_map`
  （推断会提示这一点）。
- **数组路径靠元素形状判断**（有没有 `alertname` / `name` / `title`）。嵌套很深的批量结构可能认错，
  试跑结果能立刻看出来。
- 没有 token 校验的模板是公开入口，生产环境请给模板配 token。
