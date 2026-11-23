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


_UNIT_HOURS = {"hour": 1, "day": 24, "week": 168}


def period_of(rotation: dict) -> tuple[str, int]:
    """班次周期：(unit, count)。unit ∈ hour/day/week/month。

    新数据写 period_unit + period_count；老数据只有 period_hours，按能被 168/24 整除降级。
    """
    unit = str(rotation.get("period_unit") or "").strip().lower()
    try:
        count = int(rotation.get("period_count") or 0)
    except (TypeError, ValueError):
        count = 0
    if unit in ("hour", "day", "week", "month") and count > 0:
        return unit, count
    try:
        hours = max(1, int(rotation.get("period_hours") or 24))
    except (TypeError, ValueError):
        hours = 24
    if hours % 168 == 0:
        return "week", hours // 168
    if hours % 24 == 0:
        return "day", hours // 24
    return "hour", hours


def _month_len(year: int, month: int) -> int:
    if month == 2:
        return 29 if (year % 4 == 0 and year % 100 != 0) or year % 400 == 0 else 28
    return 30 if month in (4, 6, 9, 11) else 31


def add_units(dt: datetime, unit: str, n: int) -> datetime:
    """日历加法：月按自然月加（1-31 加一月不越界），其他按固定时长。"""
    if unit == "month":
        total = dt.month - 1 + n
        year = dt.year + total // 12
        month = total % 12 + 1
        day = min(dt.day, _month_len(year, month))
        return dt.replace(year=year, month=month, day=day)
    if unit in ("hour", "day", "week"):
        return dt + timedelta(hours=_UNIT_HOURS[unit] * n)
    return dt + timedelta(days=n)


def shift_index_at(origin: datetime, dt: datetime, unit: str, count: int) -> int:
    """dt 落在第几个班次（可为负：区间起点早于第 0 班）。"""
    count = max(1, count)
    if dt >= origin:
        if unit == "month":
            months = (dt.year - origin.year) * 12 + (dt.month - origin.month)
            idx = max(0, months // count)
            while add_units(origin, unit, (idx + 1) * count) <= dt:
                idx += 1
            while idx > 0 and add_units(origin, unit, idx * count) > dt:
                idx -= 1
            return idx
        span = _UNIT_HOURS[unit] * count * 3600
        return int((dt - origin).total_seconds() // span)
    # 早于起点：往前数
    step_back = 0
    while add_units(origin, unit, -step_back * count) > dt:
        step_back += 1
        if step_back > 600:
            break
    return -step_back


def _parse_handoff(value: str) -> tuple[int, int]:
    try:
        hh, mm = str(value or "09:00").split(":")[:2]
        return max(0, min(23, int(hh))), max(0, min(59, int(mm)))
    except (ValueError, AttributeError):
        return 9, 0


def current_oncall(rotation: dict, now: datetime | None = None, overrides: list[dict] | None = None,
                   holidays: dict[str, str] | None = None) -> dict:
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

    unit, count = period_of(rotation)
    base = {
        "rotation": name,
        "members": members,
        "period_unit": unit,
        "period_count": count,
        "period_hours": _UNIT_HOURS.get(unit, 720) * count,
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

    # ② 工作日模式：只在工作日交接，非工作日由上一个工作日的人继续
    if _workdays_only(rotation):
        pts = handoff_points(rotation, holidays, until_dt=cur + timedelta(days=1))
        if pts:
            idx_now = _index_at(pts, cur)
            return {**base, "member": members[idx_now % len(members)], "index": idx_now % len(members),
                    "override": False, "shift_index": idx_now,
                    "workdays_only": True,
                    "shift_start": pts[idx_now].isoformat(),
                    "shift_end": (pts[idx_now + 1].isoformat() if idx_now + 1 < len(pts) else "")}
        # 起始日还没到：显示排第一的人，标注未开始（否则页面显示「现在谁：空」）
        return {**base, "member": members[0], "index": 0, "override": False,
                "workdays_only": True, "not_started": True}

    # ③ 班次轮换（按固定间隔）
    start = rotation.get("start_date") or cur.date()
    if isinstance(start, str):
        try:
            start = date.fromisoformat(start[:10])
        except ValueError:
            start = cur.date()
    hh, mm = _parse_handoff(str(rotation.get("handoff_time") or "09:00"))
    start_dt = datetime(start.year, start.month, start.day, hh, mm, tzinfo=tz)
    shift_idx = max(0, shift_index_at(start_dt, cur, unit, count))
    idx = shift_idx % len(members)
    shift_start = add_units(start_dt, unit, shift_idx * count)
    return {**base, "member": members[idx], "index": idx, "override": False,
            "shift_index": shift_idx,
            "shift_start": shift_start.isoformat(),
            "shift_end": add_units(shift_start, unit, count).isoformat()}


def oncall_for_service(service: str, rotations: list[dict], overrides: list[dict] | None = None,
                       holidays: dict[str, str] | None = None) -> dict | None:
    """值班表按名字对齐服务：优先 name == service，其次 name == 'default'。"""
    if not rotations:
        return None
    for r in rotations:
        if str(r.get("name") or "") == service:
            return current_oncall(r, overrides=overrides, holidays=holidays)
    for r in rotations:
        if str(r.get("name") or "") == "default":
            return current_oncall(r, overrides=overrides, holidays=holidays)
    return None


def overlaps(a_start, a_end, b_start, b_end) -> bool:
    """两个时间段是否重叠（左闭右开）。换班冲突检测就靠这条。"""
    try:
        return a_start < b_end and b_start < a_end
    except TypeError:
        return False


# ───────────────────────── 工作日 / 节假日 ─────────────────────────

def is_working_day(d: date, holidays: dict[str, str] | None = None) -> bool:
    """是否工作日。holidays: {'2026-10-01': 'holiday', '2026-10-11': 'workday'}。

    调休上班（kind=workday）优先于周末判断——中国的「周六上班」是真的要上班。
    """
    kind = (holidays or {}).get(d.isoformat())
    if kind == "workday":
        return True
    if kind == "holiday":
        return False
    return d.weekday() < 5


def _workdays_only(rotation: dict) -> bool:
    """只在工作日交接：目前只对「按日轮换」有意义。

    周/月轮换的语义是「这周/这月归谁」，把周末剔除会把「一周」变成 5 天，反而错。
    """
    unit, _count = period_of(rotation)
    return bool(rotation.get("workdays_only")) and unit == "day"


def handoff_points(rotation: dict, holidays: dict[str, str] | None = None,
                   until_dt: datetime | None = None, max_n: int = 3000) -> list[datetime]:
    """从起始日推出一串「交接时刻」。

    这是整套值班计算的底座：班次区间 = 相邻两个交接点之间。
    工作日模式下，非工作日不交接（周末/节假日由上一个工作日的人继续值），
    所以周末的告警仍然找得到人，而不是「今天没人值班」。
    """
    origin = shift_origin(rotation)
    unit, count = period_of(rotation)
    until = until_dt or (origin + timedelta(days=1))

    if _workdays_only(rotation):
        tz = origin.tzinfo
        pts: list[datetime] = []
        d = origin.date()
        guard = 0
        while guard < max_n:
            guard += 1
            cur = datetime(d.year, d.month, d.day, origin.hour, origin.minute, tzinfo=tz)
            if cur >= until:
                break
            if is_working_day(d, holidays):
                pts.append(cur)
            d += timedelta(days=1)
        return pts

    pts = []
    k = 0
    while k < max_n:
        cur = add_units(origin, unit, k * count)
        if cur >= until:
            break
        pts.append(cur)
        k += 1
    return pts


def _index_at(points: list[datetime], now: datetime) -> int:
    """now 落在第几个交接点之后的班次。"""
    idx = 0
    for i, p in enumerate(points):
        if p <= now:
            idx = i
        else:
            break
    return idx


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


def shifts_between(rotation: dict, start_dt: datetime, end_dt: datetime, overrides: list[dict] | None = None,
                   holidays: dict[str, str] | None = None):
    """列出 [start_dt, end_dt) 覆盖到的每个班次：(开始, 结束, 当班人, 是否换班)。

    日历就是靠它铺出来的——日视图看一天里的几班，周/月视图按天聚合。
    period_unit 支持 hour/day/week/month，所以「每周一换」「每月一换」也是同一条代码路径。
    """
    members = _as_list(rotation.get("members"))
    if not members:
        return []
    unit, count = period_of(rotation)

    # 工作日模式：直接用交接点铺区间（周末/节假日不换人）
    if _workdays_only(rotation):
        pts = handoff_points(rotation, holidays, until_dt=end_dt + timedelta(days=14))
        out = []
        for i, cur in enumerate(pts):
            if i + 1 >= len(pts):
                break
            nxt = pts[i + 1]
            if nxt <= start_dt:
                continue
            member = members[i % len(members)]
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
            out.append({"start": max(cur, start_dt), "end": min(nxt, end_dt),
                        "origin_start": cur, "origin_end": nxt, "member": member,
                        "override": override, "shift_index": i,
                        "period_unit": "day", "period_count": count,
                        "workdays_only": True})
            if nxt >= end_dt:
                break
        return out

    origin = shift_origin(rotation)
    idx = max(0, shift_index_at(origin, start_dt, unit, count))
    cur = add_units(origin, unit, idx * count)
    out = []
    guard = 0
    while cur < end_dt and guard < 600:
        guard += 1
        nxt = add_units(cur, unit, count)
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
                        "origin_start": cur, "origin_end": nxt, "member": member,
                        "override": override, "shift_index": idx,
                        "period_unit": unit, "period_count": count})
        cur = nxt
        idx += 1
    return out
