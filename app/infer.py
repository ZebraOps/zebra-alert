"""从一条真实样例推断字段映射草案。

**规则引擎，不是模型。** 告警接入不能依赖模型猜字段：样例里的 `labels.alertname`、
`severity`、`status` 是行业共识，规则能覆盖绝大多数约定；剩下的人改两下就行。
这条路零成本、可复现、可解释，模型挂了也不影响接告警。

推断结果仍然是 `alert_source_mappings.mapping` 的形状（items_path / fields /
labels_path / severity_map / defaults），所以保存后走的就是既有的接入链路，
不存在「向导写一套、运行时另一套」。
"""
from __future__ import annotations

from typing import Any, Iterable

from .normalize import map_severity

# 每个目标字段的候选键名，按「越靠前越可信」排。
# 顺序有讲究：alertname 比 title 更可能是告警名，severity 比 level 更标准。
TARGETS: dict[str, list[str]] = {
    "name": ["alertname", "alert_name", "alertName", "rule_name", "name", "title", "alert", "rule", "event_name", "trigger"],
    "severity": ["severity", "severity_text", "level", "priority", "sev", "urgency"],
    "service": ["service", "service_name", "app", "application", "job", "component", "source"],
    "environment": ["env", "environment", "stage", "cluster", "namespace"],
    "status": ["status", "state", "alert_state"],
    "summary": ["summary", "description", "message", "text", "content", "detail", "desc"],
    "entity_id": ["instance", "host", "hostname", "pod", "node", "device", "ip"],
}

# 源类型的先验：只在并列时用来加分，不影响「样例里根本没有这个键」的判断
KIND_HINTS: dict[str, dict[str, str]] = {
    "alertmanager": {"items_path": "alerts", "labels_path": "labels"},
    "prometheus": {"items_path": "alerts", "labels_path": "labels"},
    "feishu": {"labels_path": "labels"},
    "zabbix": {"labels_path": ""},
    "generic": {},
}

MAX_DEPTH = 5


def _walk(node: Any, prefix: str = "", depth: int = 0) -> Iterable[tuple[str, str, Any]]:
    """展开出 (路径, 键名, 值)。只走 dict，不下钻 list（list 单独处理成 items）。"""
    if depth > MAX_DEPTH or not isinstance(node, dict):
        return
    for key, val in node.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        yield path, str(key), val
        if isinstance(val, dict):
            yield from _walk(val, path, depth + 1)


def _find_items(payload: Any) -> tuple[str, list[dict]]:
    """找「告警条目所在的数组」：取层数最浅、且元素看起来像告警的那一个。

    判断「像告警」用一条：元素里有 name/alertname/title/severity 之类的键。
    找不到就当作单条告警，items_path 留空。
    """
    best: tuple[int, str, list[dict]] | None = None
    queue: list[tuple[str, Any, int]] = [("", payload, 0)]
    looks = {"alertname", "alert_name", "name", "title", "severity", "level", "status"}
    while queue:
        path, node, depth = queue.pop(0)
        if depth > MAX_DEPTH:
            continue
        if isinstance(node, dict):
            for key, val in node.items():
                p = f"{path}.{key}" if path else str(key)
                if isinstance(val, list) and val and all(isinstance(x, dict) for x in val):
                    keys = {str(k).lower() for x in val[:3] for k in x.keys()}
                    if keys & looks:
                        if best is None or depth < best[0]:
                            best = (depth, p, val)
                elif isinstance(val, (dict, list)):
                    queue.append((p, val, depth + 1))
    if best:
        return best[1], best[2]
    if isinstance(payload, list):
        return "", [x for x in payload if isinstance(x, dict)]
    return "", [payload] if isinstance(payload, dict) else []


def _pick_path(pairs: list[tuple[str, str, Any]], synonyms: list[str], kind: str) -> tuple[str, str] | None:
    """按候选键名找字段路径。返回 (路径, 说明)。

    打分：键名越靠前越可信 → 命中越浅越可信 → Prometheus 风格的 `labels.x` 加分。
    """
    labels_first = {"name", "severity", "service", "environment", "entity_id"}
    best: tuple[float, str, str] | None = None
    for idx, syn in enumerate(synonyms):
        for path, key, _val in pairs:
            if key.lower() != syn.lower():
                continue
            depth = path.count(".")
            score = 100 - idx * 5 - depth * 3
            if kind in ("alertmanager", "prometheus") and path.startswith("labels.") and syn in labels_first:
                score += 6
            # annotations 里的 summary 是惯用法，给它一点分，但别盖过顶层的
            if path.startswith("annotations."):
                score += 2
            if best is None or score > best[0]:
                best = (score, path, f"键名 {syn}")
    if best:
        return best[1], best[2]
    return None


def _severity_map_for(items: list[dict], path: str) -> dict[str, str]:
    """把样例里出现过的原始级别翻译成 ZebraAlert 的 P 档，生成对照表。

    只收录「翻译后与原文不同」的值：原文已经是 P0/P1/P2 时不需要再映射一次。
    """
    out: dict[str, str] = {}
    for item in items:
        raw = _value_at(item, path)
        if raw is None or raw == "":
            continue
        key = str(raw).strip().lower()
        mapped = map_severity(key)
        if key != mapped.lower():
            out[key] = mapped
    return out


def _value_at(item: dict, path: str) -> Any:
    cur: Any = item
    for part in path.split("|")[0].strip().split("."):
        if not part:
            continue
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def draft(source_kind: str, sample: Any) -> dict:
    """推断草案。返回 draft + 每条推断的出处 + 风险提示。"""
    kind = (source_kind or "generic").lower()
    hints = KIND_HINTS.get(kind, {})
    items_path, items = _find_items(sample)

    # 字段从「条目」里找，不从整份 payload 找：顶层可能有 metadata 之类的干扰键
    pairs: list[tuple[str, str, Any]] = []
    if items:
        pairs = list(_walk(items[0]))
        # 多个条目各取一次，取第一个有值的（有的条目字段可能缺省）
        for it in items[1:4]:
            pairs.extend(_walk(it))

    fields: dict[str, str] = {}
    found: list[dict] = []
    for target, synonyms in TARGETS.items():
        hit = _pick_path(pairs, synonyms, kind)
        if not hit:
            continue
        path, why = hit
        # 同一个路径不要占两个目标：summary 与 name 常常都指向 title
        if path in fields.values() and target in ("summary", "entity_id"):
            continue
        fields[target] = path
        found.append({"target": target, "path": path, "why": why})

    # labels 整块复制：实体推断、静默匹配、抖动抑制都靠它
    labels_path = ""
    if any(p == "labels" for p, _k, _v in pairs):
        labels_path = "labels"
    elif hints.get("labels_path"):
        labels_path = hints["labels_path"]

    # status/severity 一定要有：没有状态没法判断恢复，没有级别全落到 P2
    if "status" not in fields:
        fields["status"] = "status"
    severity_map: dict[str, str] = {}
    if "severity" in fields:
        severity_map = _severity_map_for(items, fields["severity"])

    defaults: dict[str, Any] = {}
    if "severity" not in fields:
        defaults["severity"] = "P2"

    warnings: list[str] = []
    if not items:
        warnings.append("样例里没有解析出任何条目：确认它是不是 JSON，以及告警条目所在的数组路径")
    if "name" not in fields:
        warnings.append("找不到告警名（alertname / name / title）：没有名字的条目会被丢弃")
    if "severity" not in fields:
        warnings.append("找不到级别字段，全部按 P2 处理——确认源里是不是真的没有级别")
    if "service" not in fields and labels_path:
        warnings.append("没有独立的 service 字段，落到 labels.service / labels.app 由 normalize 兜底")
    if items_path == "" and items:
        warnings.append("样例看起来是单条告警；如果同一个请求可能带多条，需要指定数组路径")
    if severity_map and len(severity_map) == 1:
        only = next(iter(severity_map))
        warnings.append(f"样例里只出现了一个级别「{only}」，别的级别上线后会落到 P2，建议手动补全对照表")

    return {
        "draft": {
            "items_path": items_path,
            "fields": fields,
            "labels_path": labels_path,
            "severity_map": severity_map,
            "defaults": defaults,
        },
        "found": found,
        "warnings": warnings,
        "item_count": len(items),
        "kind": kind,
    }
