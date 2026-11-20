"""Alertmanager / generic / Zabbix 三种来源的归一化。

原则：**非 HTTP 的部分在这里做纯函数**，不碰数据库，方便单测。
每个适配器都返回 list[dict]，字段固定为：
    name, severity, service, environment, summary, description,
    labels, annotations, starts_at, ends_at, status, fingerprint
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Iterable


SEVERITY_CRITICAL = {"critical", "fatal", "emergency", "page", "p0", "sev0", "sev1", "high", "error"}
SEVERITY_WARNING = {"warning", "warn", "p1", "sev2", "medium", "major"}
# 其余一律 P2（info / low / notice / p2 ...）


def map_severity(raw: Any) -> str:
    v = str(raw or "").strip().lower()
    if v in SEVERITY_CRITICAL:
        return "P0"
    if v in SEVERITY_WARNING:
        return "P1"
    return "P2"


def parse_ts(value: Any) -> datetime | None:
    """Alertmanager 给 RFC3339；Zabbix/通用来源可能给秒级时间戳。"""
    if value in (None, "", 0):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    # Alertmanager 用 0001-01-01 表示「还没恢复」，必须当空值处理
    if dt.year <= 1:
        return None
    return dt


def fingerprint(parts: Iterable[Any]) -> str:
    payload = "\x1f".join("" if p is None else str(p).strip().lower() for p in parts)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:32]


def _pick(labels: dict, *keys: str) -> str:
    for k in keys:
        v = labels.get(k)
        if v not in (None, ""):
            return str(v).strip()
    return ""


def normalize_alertmanager(payload: dict) -> list[dict]:
    """Alertmanager webhook v4：{status, alerts:[{status, labels, annotations, startsAt, endsAt, fingerprint}]}"""
    out: list[dict] = []
    for item in payload.get("alerts") or []:
        labels = {str(k): str(v) for k, v in (item.get("labels") or {}).items()}
        annotations = {str(k): str(v) for k, v in (item.get("annotations") or {}).items()}
        status = str(item.get("status") or payload.get("status") or "firing").lower()
        name = _pick(labels, "alertname", "name") or "unnamed"
        service = _pick(labels, "service", "app", "job", "container")
        environment = _pick(labels, "env", "environment", "cluster", "namespace")
        starts_at = parse_ts(item.get("startsAt")) or datetime.now(timezone.utc)
        ends_at = parse_ts(item.get("endsAt"))
        if status == "resolved" and ends_at is None:
            ends_at = datetime.now(timezone.utc)
        # 优先用 Alertmanager 自己的 fingerprint，保证重启后仍是同一条
        key = item.get("fingerprint") or fingerprint(["alertmanager", name, service, environment, labels.get("instance")])
        out.append(
            {
                "name": name,
                "severity": map_severity(labels.get("severity") or annotations.get("severity")),
                "service": service,
                "environment": environment,
                "summary": annotations.get("summary") or name,
                "description": annotations.get("description") or "",
                "labels": labels,
                "annotations": annotations,
                "starts_at": starts_at,
                "ends_at": ends_at,
                "status": "resolved" if status == "resolved" else "firing",
                "fingerprint": str(key),
            }
        )
    return out


def normalize_generic(payload: dict) -> list[dict]:
    """通用 JSON：字段最少要求 name/severity，其余可空。

    支持一次传一条，或 {"alerts": [...]} 批量。
    """
    items = payload.get("alerts") if isinstance(payload.get("alerts"), list) else [payload]
    out: list[dict] = []
    for item in items:
        labels = {str(k): str(v) for k, v in (item.get("labels") or {}).items()}
        annotations = {str(k): str(v) for k, v in (item.get("annotations") or {}).items()}
        name = str(item.get("name") or labels.get("alertname") or "unnamed")
        service = str(item.get("service") or _pick(labels, "service", "app"))
        environment = str(item.get("environment") or _pick(labels, "env", "environment"))
        status = str(item.get("status") or "firing").lower()
        starts_at = parse_ts(item.get("starts_at") or item.get("startsAt")) or datetime.now(timezone.utc)
        ends_at = parse_ts(item.get("ends_at") or item.get("endsAt"))
        if status == "resolved" and ends_at is None:
            ends_at = datetime.now(timezone.utc)
        out.append(
            {
                "name": name,
                "severity": map_severity(item.get("severity")),
                "service": service,
                "environment": environment,
                "summary": str(item.get("summary") or name),
                "description": str(item.get("description") or ""),
                "labels": labels,
                "annotations": annotations,
                "starts_at": starts_at,
                "ends_at": ends_at,
                "status": "resolved" if status == "resolved" else "firing",
                "fingerprint": str(item.get("fingerprint") or fingerprint(["generic", name, service, environment])),
            }
        )
    return out


def normalize_zabbix(payload: dict) -> list[dict]:
    """Zabbix media type / 动作脚本常见字段：host、trigger、severity(0-5)、status。"""
    items = payload.get("alerts") if isinstance(payload.get("alerts"), list) else [payload]
    zabbix_severity = {"0": "P2", "1": "P2", "2": "P1", "3": "P1", "4": "P0", "5": "P0"}
    out: list[dict] = []
    for item in items:
        service = str(item.get("host") or item.get("hostname") or "")
        name = str(item.get("trigger") or item.get("name") or "zabbix-trigger")
        env = str(item.get("environment") or item.get("env") or "")
        status = str(item.get("status") or "firing").lower()
        sev = zabbix_severity.get(str(item.get("severity", "")).strip())
        starts_at = parse_ts(item.get("starts_at") or item.get("clock")) or datetime.now(timezone.utc)
        ends_at = parse_ts(item.get("ends_at"))
        if status in ("ok", "resolved") and ends_at is None:
            ends_at = datetime.now(timezone.utc)
        out.append(
            {
                "name": name,
                "severity": sev or map_severity(item.get("severity_text")),
                "service": service,
                "environment": env,
                "summary": str(item.get("summary") or name),
                "description": str(item.get("description") or ""),
                "labels": {"host": service, "trigger": name},
                "annotations": {},
                "starts_at": starts_at,
                "ends_at": ends_at,
                "status": "resolved" if status in ("ok", "resolved") else "firing",
                "fingerprint": str(item.get("fingerprint") or fingerprint(["zabbix", name, service, env])),
            }
        )
    return out


NORMALIZERS = {
    "alertmanager": normalize_alertmanager,
    "generic": normalize_generic,
    "zabbix": normalize_zabbix,
}
