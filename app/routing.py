"""通道、路由、值班表：把「这条告警该谁看」算清楚。

三层职责（别混）：
  通道 channel   —— 发到哪里（飞书 / 通用 webhook / 只记日志）
  路由 route     —— 哪类告警走哪个通道（priority 小的先匹配，**命中即停**）
  值班 oncall    —— 现在是誰（按自然日轮换，写进消息正文）

「命中即停」是刻意的：一条告警同时进三个群，等于三个群都要有人重新判断要不要处理。
需要广播就在一条路由里配多个通道，而不是让匹配继续往下跑。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any


def _as_list(v: Any) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [v]
    if isinstance(v, list):
        return [str(x) for x in v]
    return []


def route_matches(route: dict, alert: dict) -> bool:
    m = route.get("matcher") or {}
    if not isinstance(m, dict) or not m:
        return True  # 空匹配 = 兜底
    sev = _as_list(m.get("severity"))
    if sev and str(alert.get("severity") or "") not in sev:
        return False
    for key in ("service", "environment", "signal_kind"):
        want = m.get(key)
        if want and str(alert.get(key) or "") != str(want):
            return False
    contains = str(m.get("name_contains") or "").strip()
    if contains and contains.lower() not in str(alert.get("name") or "").lower():
        return False
    return True


def pick_channels(alert: dict, routes: list[dict]) -> tuple[list[str], str]:
    """返回 (通道名列表, 命中的路由名)。没有路由命中 → ([], "")。"""
    for r in sorted((x for x in routes if x.get("enabled", True)), key=lambda x: int(x.get("priority") or 100)):
        if route_matches(r, alert):
            return _as_list(r.get("channel_names")), str(r.get("name") or "")
    return [], ""


def current_oncall(rotation: dict, now: datetime | None = None) -> dict:
    """按自然日轮换：第 0 天是 members[0]，每天下移一位。"""
    members = _as_list(rotation.get("members"))
    if not members:
        return {"rotation": rotation.get("name"), "member": "", "index": -1, "members": []}
    start = rotation.get("start_date") or date.today()
    if isinstance(start, str):
        try:
            start = date.fromisoformat(start[:10])
        except ValueError:
            start = date.today()
    today = (now or datetime.now(timezone.utc)).astimezone(timezone(timedelta(hours=8))).date()
    idx = (today - start).days % len(members) if (today - start).days >= 0 else 0
    return {
        "rotation": rotation.get("name"),
        "member": members[idx],
        "index": idx,
        "members": members,
        "date": today.isoformat(),
    }


def oncall_for_service(service: str, rotations: list[dict]) -> dict | None:
    """值班表按名字对齐服务：优先 name == service，其次 name == 'default'。"""
    if not rotations:
        return None
    for r in rotations:
        if str(r.get("name") or "") == service:
            return current_oncall(r)
    for r in rotations:
        if str(r.get("name") or "") == "default":
            return current_oncall(r)
    return None
