"""字段映射模板：把「各种来源的原生字段」翻译成 ZebraAlert 的统一结构。

只做翻译，不做判断。实体推断、指纹、去重、抑制这些仍然由 normalize / signals
统一处理——否则每个源一套规则，等于把平台拆成 N 个半成品。

路径语法（故意做得极简，不引入 JSONPath 引擎）：
    "labels.service|service"      → 优先取 labels.service，取不到再取 service
    "data.alerts"                 → 嵌套键用点号
取不到就返回 None，由 defaults 兜底。
"""
from __future__ import annotations

from typing import Any

MISSING = object()


def pick(payload: Any, path: str) -> Any:
    """按 a.b.c 取值；path 支持 | 分隔的多个候选。取不到返回 MISSING。"""
    if not path:
        return MISSING
    for candidate in str(path).split("|"):
        cur = payload
        ok = True
        for part in candidate.strip().split("."):
            if not part:
                continue
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                ok = False
                break
        if ok:
            return cur
    return MISSING


def _as_str(v: Any) -> str:
    if v is MISSING or v is None:
        return ""
    if isinstance(v, (dict, list)):
        return ""
    return str(v)


def to_generic_items(payload: Any, mapping: dict) -> list[dict]:
    """把一份原始 payload 翻译成多个「通用条目」（供 normalize_generic 使用）。

    返回的条目结构就是 /alert/api/ingest/generic 接受的形状，
    这样接入路径和手写调用完全一致，出问题时可以拿同样的 payload 对照验证。
    """
    mapping = mapping or {}
    items_path = str(mapping.get("items_path") or "").strip()
    raw_items = pick(payload, items_path) if items_path else payload
    if raw_items is MISSING or raw_items is None:
        raw_items = payload
    if isinstance(raw_items, dict):
        items = [raw_items]
    elif isinstance(raw_items, list):
        items = [x for x in raw_items if isinstance(x, dict)]
    else:
        items = []

    fields: dict[str, str] = mapping.get("fields") or {}
    sev_map: dict[str, str] = {str(k).lower(): str(v) for k, v in (mapping.get("severity_map") or {}).items()}
    defaults: dict[str, Any] = mapping.get("defaults") or {}
    labels_path = str(mapping.get("labels_path") or "").strip()

    out: list[dict] = []
    for item in items:
        rec: dict[str, Any] = {}
        for key, path in fields.items():
            val = pick(item, str(path))
            if val is not MISSING and val is not None and val != "":
                rec[key] = val
            elif key in defaults:
                rec[key] = defaults[key]

        # 严重级别：先按模板映射表翻译，翻不到就原样交给 normalize 的通用映射
        sev_raw = _as_str(rec.get("severity")).strip().lower()
        if sev_raw and sev_raw in sev_map:
            rec["severity"] = sev_map[sev_raw]

        # 标签：整块复制（用于实体推断与静默匹配）
        if labels_path:
            labels = pick(item, labels_path)
            if isinstance(labels, dict) and labels:
                rec["labels"] = {str(k): str(v) for k, v in labels.items()}

        # 状态：只有明确的恢复语义才算 resolved，其余一律 firing（漏报比误报危险）
        status = _as_str(rec.get("status")).strip().lower()
        rec["status"] = "resolved" if status in ("resolved", "ok", "recovered", "closed", "恢复") else "firing"

        # 实体：模板里写了 entity_id 就直接用，别再让 normalize 猜
        if rec.get("entity_id"):
            rec.setdefault("entity_kind", "")

        if not _as_str(rec.get("name")):
            continue  # 没有名字的条目无法去重，直接丢弃
        out.append(rec)
    return out


def sample(mapping: dict) -> dict:
    """给页面「试映射」用的空样本：把模板里提到的字段路径列出来，便于填样本。"""
    paths: list[str] = []
    for p in (mapping.get("fields") or {}).values():
        for cand in str(p).split("|"):
            c = cand.strip()
            if c and c not in paths:
                paths.append(c)
    if mapping.get("items_path"):
        paths.insert(0, str(mapping["items_path"]))
    return {"paths": paths}
