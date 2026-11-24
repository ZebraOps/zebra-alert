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


# ---------------------------------------------------------------- 统一信号模型
# signal_kind：决定同类合并策略；entity：跨源关联的锚点（见 docs/INGESTION-DESIGN.md §2）

SIGNAL_METRIC_ALERT = "metric_alert"
SIGNAL_CLOUD_EVENT = "cloud_event"
SIGNAL_MIDDLEWARE_EVENT = "middleware_event"
SIGNAL_LOG_ANOMALY = "log_anomaly"
SIGNAL_MANUAL = "manual"
SIGNAL_UNKNOWN = "unknown"

MIDDLEWARE_TOKENS = ("kafka", "redis", "mysql", "postgres", "pgsql", "rabbit", "mongo", "elastic", "zookeeper", "nacos")


def derive_entity(labels: dict, service: str) -> tuple[str, str]:
    """从标签里挑最具体的实体：pod > db > host > service。

    顺序有讲究：一个 Pod 的告警比它所属服务的告警更具体，
    关联时应该先挂到 Pod 上，再由拓扑聚合到服务。
    """
    pod = _pick(labels, "pod", "pod_name")
    if pod:
        return "pod", pod
    db = _pick(labels, "db", "database", "dbname", "rds_instance")
    if db:
        return "db", db
    host = _pick(labels, "instance", "host", "node", "ip")
    if host:
        return "host", host.split(":")[0]
    queue = _pick(labels, "queue", "topic", "consumer_group")
    if queue:
        return "queue", queue
    if service:
        return "service", service
    return "", ""


LOG_SOURCE_TOKENS = ("loki", "elastic", "elasticsearch", "sls", "cloudwatch-logs", "filebeat", "fluent")


def infer_cloudevent_kind(ce_type: str, ce_source: str, name: str, labels: dict) -> str:
    """CloudEvents 的种类判定：日志源 → log_anomaly，中间件 → middleware_event，其余云事件。"""
    t = (ce_type or "").lower()
    src = (ce_source or "").lower()
    if t.startswith("log.") or t.startswith("logs.") or any(tok in src for tok in LOG_SOURCE_TOKENS):
        return SIGNAL_LOG_ANOMALY
    if any(tok in t for tok in MIDDLEWARE_TOKENS):
        return SIGNAL_MIDDLEWARE_EVENT
    return infer_signal_kind(f"{ce_type} {name}", labels, SIGNAL_CLOUD_EVENT)


def infer_signal_kind(name: str, labels: dict, default: str = SIGNAL_UNKNOWN) -> str:
    text = " ".join([str(name or ""), " ".join(str(v) for v in labels.values())]).lower()
    if any(tok in text for tok in MIDDLEWARE_TOKENS):
        return SIGNAL_MIDDLEWARE_EVENT
    return default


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
        entity_kind, entity_id = derive_entity(labels, service)
        out.append(
            {
                "signal_kind": infer_signal_kind(name, labels, SIGNAL_METRIC_ALERT),
                "entity_kind": str(labels.get("entity_kind") or entity_kind),
                "entity_id": str(labels.get("entity_id") or entity_id),
                "source_ref": {"generator": item.get("generatorURL") or ""},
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
        entity_kind, entity_id = derive_entity(labels, service)
        out.append(
            {
                "signal_kind": str(item.get("signal_kind") or infer_signal_kind(name, labels, SIGNAL_MANUAL)),
                "entity_kind": str(item.get("entity_kind") or entity_kind),
                "entity_id": str(item.get("entity_id") or entity_id),
                "source_ref": item.get("source_ref") or {},
                "name": name,
                # 级别可能写在顶层，也可能塞在 labels/annotations 里（Prometheus 风格）。
                # 只看顶层会让「labels: {severity: critical}」这类真实 payload 全落到 P2——
                # 这是接真实流量时才暴露的坑。
                "severity": map_severity(item.get("severity") or labels.get("severity")
                                         or annotations.get("severity")),
                "service": service,
                "environment": environment,
                "summary": str(item.get("summary") or annotations.get("summary") or name),
                "description": str(item.get("description") or ""),
                "labels": labels,
                "annotations": annotations,
                "starts_at": starts_at,
                "ends_at": ends_at,
                "status": "resolved" if status == "resolved" else "firing",
                # 指纹必须包含实体：两台机器都报 NodeDown 时，没有 entity 会被合并成一条，
                # 于是「node-2 挂了」被并进「node-1 挂了」，连带抑制关系全错。实测踩过。
                "fingerprint": str(
                    item.get("fingerprint")
                    or fingerprint(["generic", name, service, environment, entity_kind, entity_id])
                ),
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
        _labels = {"host": service, "trigger": name}
        entity_kind, entity_id = derive_entity({"host": service}, service)
        out.append(
            {
                "signal_kind": SIGNAL_METRIC_ALERT,
                "entity_kind": entity_kind,
                "entity_id": entity_id,
                "source_ref": {"eventid": str(item.get("eventid") or "")},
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
                "fingerprint": str(
                    item.get("fingerprint")
                    or fingerprint(["zabbix", name, service, env, entity_kind, entity_id])
                ),
            }
        )
    return out


def normalize_cloudevents(payload: dict) -> list[dict]:
    """CloudEvents 1.0（云事件总线统一格式）。

    为什么要走这个入口：阿里云/腾讯云/AWS/Cloudflare 的事件回调字段完全不一样，
    但都能转成 CloudEvents。接一次标准，比接 N 个厂商格式划算。
    幂等键用 CloudEvents 的 `id`：事件总线重投是常态，不能靠内容哈希。
    """
    items = payload.get("alerts") if isinstance(payload.get("alerts"), list) else [payload]
    out: list[dict] = []
    for ce in items:
        data = ce.get("data") or {}
        if isinstance(data, str):
            try:
                import json as _json

                data = _json.loads(data)
            except ValueError:
                data = {"message": data}
        if not isinstance(data, dict):
            data = {"message": str(data)}

        ce_type = str(ce.get("type") or "").strip()
        short_type = ce_type.split(".")[-1] if ce_type else "event"
        name = str(data.get("alertname") or data.get("eventType") or data.get("name") or short_type)
        severity_raw = (
            data.get("severity")
            or ce.get("severity")            # CloudEvents 扩展属性
            or data.get("level")
            or data.get("priority")
        )
        subject = str(ce.get("subject") or "")
        labels = {str(k): str(v) for k, v in (data.get("labels") or {}).items()}
        if subject:
            labels.setdefault("subject", subject)
        service = str(data.get("service") or _pick(labels, "service", "app") or subject.split("/")[0])
        environment = str(data.get("environment") or data.get("env") or _pick(labels, "env", "environment"))
        status = str(data.get("status") or ("resolved" if str(data.get("state", "")).lower() in ("resolved", "ok", "normal") else "firing")).lower()
        starts_at = parse_ts(ce.get("time") or data.get("starts_at") or data.get("time")) or datetime.now(timezone.utc)
        ends_at = parse_ts(data.get("ends_at") or data.get("endTime"))
        if status == "resolved" and ends_at is None:
            ends_at = datetime.now(timezone.utc)

        entity_kind, entity_id = derive_entity({**labels, **({"db": data["db"]} if data.get("db") else {})}, service)
        # 上游显式给了实体就听上游的（云事件里 subject 往往就是资源 id）
        if data.get("entity_kind") or data.get("entity_id"):
            entity_kind = str(data.get("entity_kind") or entity_kind)
            entity_id = str(data.get("entity_id") or entity_id)

        kind_default = SIGNAL_CLOUD_EVENT
        out.append(
            {
                "signal_kind": infer_cloudevent_kind(ce_type, str(ce.get("source") or ""), name, labels),
                "entity_kind": entity_kind,
                "entity_id": entity_id,
                "source_ref": {
                    "ce_source": str(ce.get("source") or ""),
                    "ce_id": str(ce.get("id") or ""),
                    "url": str(data.get("url") or data.get("dashboard") or ""),
                },
                "name": name,
                "severity": map_severity(severity_raw),
                "service": service,
                "environment": environment,
                "summary": str(data.get("summary") or data.get("message") or name),
                "description": str(data.get("description") or ""),
                "labels": labels,
                "annotations": {str(k): str(v) for k, v in (data.get("annotations") or {}).items()},
                "starts_at": starts_at,
                "ends_at": ends_at,
                "status": "resolved" if status == "resolved" else "firing",
                # CloudEvents id 是幂等键；没有 id 时退化成内容指纹
                "fingerprint": fingerprint(["cloudevents", ce.get("source"), ce.get("id") or name, entity_id or service, environment]),
            }
        )
    return out


NORMALIZERS = {
    "cloudevents": normalize_cloudevents,
    "alertmanager": normalize_alertmanager,
    "generic": normalize_generic,
    "zabbix": normalize_zabbix,
}
