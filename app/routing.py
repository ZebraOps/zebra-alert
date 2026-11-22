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


def _parse_handoff(value: str) -> tuple[int, int]:
    try:
        hh, mm = str(value or "09:00").split(":")[:2]
        return max(0, min(23, int(hh))), max(0, min(59, int(mm)))
    except (ValueError, AttributeError):
        return 9, 0


def current_oncall(rotation: dict, now: datetime | None = None, overrides: list[dict] | None = None) -> dict:
    """算「现在谁值班」。

    规则（按优先级）：
      1. 临时换班：有覆盖当前时刻的记录，直接用覆盖的人（请假/顶班都靠这个）
      2. 班次轮换：每 period_hours 一班，从 start_date + handoff_time 起算，
         第 N 班的当班人 = members[N % len]；period_hours=12 就是白/夜两班倒
    """
    members = _as_list(rotation.get("members"))
    name = rotation.get("name")
    tzname = str(rotation.get("timezone") or "Asia/Shanghai")
    try:
        tz = timezone(timedelta(hours=8)) if tzname == "Asia/Shanghai" else timezone.utc
    except Exception:  # noqa: BLE001
        tz = timezone(timedelta(hours=8))
    cur = (now or datetime.now(timezone.utc)).astimezone(tz)

    base = {
        "rotation": name,
        "members": members,
        "period_hours": int(rotation.get("period_hours") or 24),
        "handoff_time": str(rotation.get("handoff_time") or "09:00"),
        "date": cur.date().isoformat(),
    }

    # ① 临时换班优先
    for ov in overrides or []:
        if str(ov.get("rotation_name")) != str(name):
            continue
        try:
            if ov["start_at"] <= cur <= ov["end_at"]:
                return {**base, "member": str(ov.get("member") or ""), "index": -1,
                        "override": True, "reason": ov.get("reason") or ""}
        except TypeError:
            continue

    if not members:
        return {**base, "member": "", "index": -1, "override": False}

    # ② 班次轮换
    start = rotation.get("start_date") or cur.date()
    if isinstance(start, str):
        try:
            start = date.fromisoformat(start[:10])
        except ValueError:
            start = cur.date()
    hh, mm = _parse_handoff(str(rotation.get("handoff_time") or "09:00"))
    start_dt = datetime(start.year, start.month, start.day, hh, mm, tzinfo=tz)
    period = max(1, int(rotation.get("period_hours") or 24))
    elapsed_h = (cur - start_dt).total_seconds() / 3600.0
    shift_idx = 0 if elapsed_h < 0 else int(elapsed_h // period)
    idx = shift_idx % len(members)
    shift_start = start_dt + timedelta(hours=shift_idx * period)
    return {**base, "member": members[idx], "index": idx, "override": False,
            "shift_index": shift_idx,
            "shift_start": shift_start.isoformat(),
            "shift_end": (shift_start + timedelta(hours=period)).isoformat()}


def oncall_for_service(service: str, rotations: list[dict], overrides: list[dict] | None = None) -> dict | None:
    """值班表按名字对齐服务：优先 name == service，其次 name == 'default'。"""
    if not rotations:
        return None
    for r in rotations:
        if str(r.get("name") or "") == service:
            return current_oncall(r, overrides=overrides)
    for r in rotations:
        if str(r.get("name") or "") == "default":
            return current_oncall(r, overrides=overrides)
    return None


def _tz_of(rotation: dict):
    tzname = str(rotation.get("timezone") or "Asia/Shanghai")
    return timezone(timedelta(hours=8)) if tzname == "Asia/Shanghai" else timezone.utc


def shift_origin(rotation: dict):
    """第 0 班的起点：起始日 + 交接时间。"""
    tz = _tz_of(rotation)
    start = rotation.get("start_date") or date.today()
    if isinstance(start, str):
        try:
            start = date.fromisoformat(start[:10])
        except ValueError:
            start = date.today()
    hh, mm = _parse_handoff(str(rotation.get("handoff_time") or "09:00"))
    return datetime(start.year, start.month, start.day, hh, mm, tzinfo=tz)


def shifts_between(rotation: dict, start_dt: datetime, end_dt: datetime, overrides: list[dict] | None = None):
    """列出 [start_dt, end_dt) 覆盖到的每个班次：(开始, 结束, 当班人, 是否换班)。

    日历就是靠它铺出来的——日视图看一天里的几班，周/月视图按天聚合。
    """
    members = _as_list(rotation.get("members"))
    if not members:
        return []
    origin = shift_origin(rotation)
    period = max(1, int(rotation.get("period_hours") or 24))
    step = timedelta(hours=period)
    # 找到与区间相交的第一个班次
    if start_dt <= origin:
        idx = 0
    else:
        idx = int((start_dt - origin).total_seconds() // (period * 3600))
    out = []
    cur = origin + step * idx
    guard = 0
    while cur < end_dt and guard < 400:
        guard += 1
        nxt = cur + step
        if nxt > start_dt:
            member = members[idx % len(members)]
            override = False
            for ov in overrides or []:
                if str(ov.get("rotation_name")) != str(rotation.get("name")):
                    continue
                try:
                    if ov["start_at"] <= cur < ov["end_at"] or (cur <= ov["start_at"] < nxt):
                        member = str(ov.get("member") or member)
                        override = True
                        break
                except TypeError:
                    continue
            # start/end 是裁到查询区间后的；origin_start 是这一班真正的开始时刻
            out.append({"start": max(cur, start_dt), "end": min(nxt, end_dt),
                        "origin_start": cur, "member": member, "override": override,
                        "shift_index": idx})
        cur = nxt
        idx += 1
    return out
