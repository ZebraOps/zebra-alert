# 错误码（本仓库）

通用约定（HTTP 语义、信封结构、CORS 空 body 403 等）见 `zebra-ops/docs/errors.md`。以下为本仓库特有：


| 场景 | 返回 | 说明 |
|---|---|---|
| ingest 缺令牌 | 401 | 配置 `ZEBRA_ALERT_INGEST_TOKEN` 后需 `X-Alert-Token` |
| 映射模板字段错 | 400 | 试映射接口先验证 |
| 换班时段重叠 | 409 | 左闭右开，首尾相接不算冲突 |
| 批量超上限 | 400 | 单次 ≤200 |

> 平台统一错误约定：`zebra-ops/docs/errors.md`。
