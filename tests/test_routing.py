"""路由匹配与值班轮换：配错了要么没人收、要么全群轰炸。"""
from datetime import date, datetime, timedelta, timezone

from app import routing

ROUTES = [
    {"name": "p0", "priority": 10, "matcher": {"severity": ["P0"]}, "channel_names": ["p0-group", "phone"], "enabled": True},
    {"name": "db", "priority": 50, "matcher": {"service": "pg"}, "channel_names": ["dba"], "enabled": True},
    {"name": "default-all", "priority": 900, "matcher": {}, "channel_names": ["default"], "enabled": True},
]


def test_priority_first_match_wins():
    names, route = routing.pick_channels({"severity": "P0", "service": "pg"}, ROUTES)
    # P0 路由优先级更高，命中即停：不会再叠加 db 和 default
    assert route == "p0" and names == ["p0-group", "phone"]


def test_falls_through_to_service_route():
    names, route = routing.pick_channels({"severity": "P1", "service": "pg"}, ROUTES)
    assert route == "db" and names == ["dba"]


def test_default_route_catches_rest():
    names, route = routing.pick_channels({"severity": "P1", "service": "api"}, ROUTES)
    assert route == "default-all" and names == ["default"]


def test_name_contains_matcher():
    r = [{"name": "oom", "priority": 1, "matcher": {"name_contains": "oom"}, "channel_names": ["x"], "enabled": True}]
    assert routing.pick_channels({"severity": "P1", "name": "Pod OOMKilled"}, r)[1] == "oom"
    assert routing.pick_channels({"severity": "P1", "name": "CPUHigh"}, r) == ([], "")


def test_disabled_route_ignored():
    routes = [{"name": "off", "priority": 1, "matcher": {}, "channel_names": ["x"], "enabled": False}]
    assert routing.pick_channels({"severity": "P1"}, routes) == ([], "")


def _utc(y, m, d, hh=0, mm=0):
    """北京时间 = UTC+8，测试里用 UTC 构造再交给函数换算。"""
    return datetime(y, m, d, hh, mm, tzinfo=timezone.utc)


def test_daily_rotation_respects_handoff_time():
    rot = {"name": "sre", "members": ["a", "b", "c"], "start_date": "2026-11-20", "handoff_time": "09:00"}
    # 北京 09:00 = UTC 01:00；交接前还是上一位
    assert routing.current_oncall(rot, _utc(2026, 11, 21, 0, 30))["member"] == "a"
    assert routing.current_oncall(rot, _utc(2026, 11, 21, 1, 30))["member"] == "b"
    assert routing.current_oncall(rot, _utc(2026, 11, 22, 1, 30))["member"] == "c"


def test_twelve_hour_shift_rotation():
    rot = {"name": "sre", "members": ["day", "night"], "start_date": "2026-11-20",
           "handoff_time": "09:00", "period_hours": 12}
    # 北京 10:00（白班）→ day；北京 22:00（夜班）→ night；次日 10:00 → day
    assert routing.current_oncall(rot, _utc(2026, 11, 20, 2, 0))["member"] == "day"
    assert routing.current_oncall(rot, _utc(2026, 11, 20, 14, 0))["member"] == "night"
    assert routing.current_oncall(rot, _utc(2026, 11, 21, 2, 0))["member"] == "day"


def test_override_beats_rotation():
    rot = {"name": "sre", "members": ["a", "b"], "start_date": "2026-11-20", "handoff_time": "09:00"}
    ov = [{"rotation_name": "sre", "member": "替班老王",
           "start_at": _utc(2026, 11, 21, 0, 0), "end_at": _utc(2026, 11, 21, 8, 0)}]
    now = _utc(2026, 11, 21, 2, 0)  # 落在覆盖窗口内
    cur = routing.current_oncall(rot, now, overrides=ov)
    assert cur["member"] == "替班老王" and cur["override"] is True


def test_override_outside_window_ignored():
    rot = {"name": "sre", "members": ["a", "b"], "start_date": "2026-11-20", "handoff_time": "09:00"}
    ov = [{"rotation_name": "sre", "member": "替班老王",
           "start_at": _utc(2026, 11, 22, 0, 0), "end_at": _utc(2026, 11, 22, 8, 0)}]
    cur = routing.current_oncall(rot, _utc(2026, 11, 21, 2, 0), overrides=ov)
    assert cur["override"] is False and cur["member"] in ("a", "b")


def test_rotation_service_then_default():
    rots = [{"name": "default", "members": ["d"]}, {"name": "pg", "members": ["p"]}]
    assert routing.oncall_for_service("pg", rots)["member"] == "p"
    assert routing.oncall_for_service("api", rots)["member"] == "d"
    assert routing.oncall_for_service("api", []) is None


def test_shifts_between_lists_shifts_for_calendar():
    """日历要用：一天里有两班，跨夜班次裁到区间边界。"""
    rot = {"name": "sre", "members": ["a", "b"], "start_date": "2026-11-20",
           "handoff_time": "09:00", "period_hours": 12}
    d0 = datetime(2026, 11, 26, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    shifts = routing.shifts_between(rot, d0, d0 + timedelta(days=1))
    # 11-26 包含 09:00 和 21:00 两班，以及 11-25 夜班的尾巴
    starts = [s["origin_start"].strftime("%m-%d %H:%M") for s in shifts]
    assert "11-26 09:00" in starts and "11-26 21:00" in starts
    # 尾巴那一条被裁到 00:00 开始
    tail = [s for s in shifts if s["origin_start"].day == 25][0]
    assert tail["start"].hour == 0 and tail["end"].hour == 9


def test_shifts_between_daily_rotation():
    rot = {"name": "sre", "members": ["a", "b"], "start_date": "2026-11-20", "handoff_time": "09:00"}
    d0 = datetime(2026, 11, 22, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    shifts = routing.shifts_between(rot, d0, d0 + timedelta(days=1))
    # 24h 轮换：一天内只有一个班次跨进来，成员是当时值班的人
    assert len(shifts) <= 2 and all(s["member"] in ("a", "b") for s in shifts)


def test_week_rotation_changes_on_handoff_day():
    """每周一换：09:00 交接，起始 2026-11-02（周一）。"""
    rot = {"name": "sre", "members": ["a", "b"], "start_date": "2026-11-02",
           "handoff_time": "09:00", "period_unit": "week", "period_count": 1}
    # 北京 2026-11-08 08:00（仍是第 0 周）
    assert routing.current_oncall(rot, _utc(2026, 11, 8, 0, 0))["member"] == "a"
    # 北京 2026-11-09 10:00（第 1 周）
    assert routing.current_oncall(rot, _utc(2026, 11, 9, 2, 0))["member"] == "b"
    # 北京 2026-11-16 10:00（第 2 周回到 a）
    assert routing.current_oncall(rot, _utc(2026, 11, 16, 2, 0))["member"] == "a"


def test_month_rotation_uses_calendar_months():
    """每月一换：1-31 起始，2 月按自然月（不按 30 天近似）。"""
    rot = {"name": "sre", "members": ["jan", "feb", "mar"], "start_date": "2027-01-01",
           "handoff_time": "09:00", "period_unit": "month", "period_count": 1}
    assert routing.current_oncall(rot, _utc(2027, 1, 15, 2, 0))["member"] == "jan"
    assert routing.current_oncall(rot, _utc(2027, 2, 15, 2, 0))["member"] == "feb"
    assert routing.current_oncall(rot, _utc(2027, 3, 15, 2, 0))["member"] == "mar"


def test_period_falls_back_to_hours():
    """老数据只有 period_hours：12 小时仍是两班倒，24 是每天一换。"""
    assert routing.period_of({"period_hours": 12}) == ("hour", 12)
    assert routing.period_of({"period_hours": 24}) == ("day", 1)
    assert routing.period_of({"period_hours": 168}) == ("week", 1)
    rot = {"name": "sre", "members": ["day", "night"], "start_date": "2026-11-20",
           "handoff_time": "09:00", "period_hours": 12}
    # 北京 22:00 -> 夜班
    assert routing.current_oncall(rot, _utc(2026, 11, 20, 14, 0))["member"] == "night"


def test_add_units_month_clamps_day():
    from datetime import datetime as _dt
    d = _dt(2027, 1, 31, 9, 0)
    assert routing.add_units(d, "month", 1).strftime("%Y-%m-%d") == "2027-02-28"
    assert routing.add_units(d, "month", 2).strftime("%Y-%m-%d") == "2027-03-31"


def test_overlaps_semantics():
    """换班冲突检测：左闭右开，首尾相接不算冲突。"""
    from datetime import datetime as _d
    a0, a1 = _d(2026, 11, 26, 9, 0), _d(2026, 11, 27, 9, 0)
    assert routing.overlaps(a0, a1, _d(2026, 11, 26, 10, 0), _d(2026, 11, 26, 12, 0)) is True
    assert routing.overlaps(a0, a1, _d(2026, 11, 27, 9, 0), _d(2026, 11, 28, 9, 0)) is False
    assert routing.overlaps(a0, a1, _d(2026, 11, 25, 9, 0), _d(2026, 11, 26, 9, 0)) is False
    assert routing.overlaps(a0, a1, _d(2026, 11, 25, 9, 0), _d(2026, 11, 28, 9, 0)) is True


def test_channel_health_rate_semantics():
    """成功率只算 sent/failed；skipped（静默/抖动/冷却）不算失败。"""
    def rate(sent, failed, skipped):
        attempted = sent + failed
        return round(sent / attempted, 3) if attempted else None
        # skipped 不参与：它是策略生效，不是通道坏了

    assert rate(10, 0, 5) == 1.0
    assert rate(9, 1, 3) == 0.9
    assert rate(0, 4, 0) == 0.0
    assert rate(0, 0, 7) is None  # 全是 skipped -> 没有可判定的成功率


# ── 工作日 / 节假日 ──

def test_is_working_day_basics():
    from datetime import date as _date
    # 2026-11-27 周五 / 11-28 周六 / 11-30 周一
    assert routing.is_working_day(_date(2026, 11, 27)) is True
    assert routing.is_working_day(_date(2026, 11, 28)) is False
    # 调休上班：周六也算工作日（中国的「补班」）
    assert routing.is_working_day(_date(2026, 11, 28), {"2026-11-28": "workday"}) is True
    # 节假日：周三也休息
    assert routing.is_working_day(_date(2026, 11, 25), {"2026-11-25": "holiday"}) is False


def test_workdays_only_keeps_friday_person_on_weekend():
    """只在工作日交接：周六周日仍由周五那位继续——周末出事也有人。"""
    rot = {"name": "sre", "members": ["a", "b"], "start_date": "2026-11-27",
           "handoff_time": "09:00", "period_unit": "day", "period_count": 1,
           "workdays_only": True}
    # 11-27 周五 10:00 -> a；11-28 周六 10:00 -> 仍是 a；11-30 周一 10:00 -> b
    assert routing.current_oncall(rot, _utc(2026, 11, 27, 2, 0))["member"] == "a"
    assert routing.current_oncall(rot, _utc(2026, 11, 28, 2, 0))["member"] == "a"
    assert routing.current_oncall(rot, _utc(2026, 11, 30, 2, 0))["member"] == "b"


def test_workdays_only_skips_holiday():
    rot = {"name": "sre", "members": ["a", "b", "c"], "start_date": "2026-11-23",
           "handoff_time": "09:00", "period_unit": "day", "period_count": 1,
           "workdays_only": True}
    hol = {"2026-11-24": "holiday"}   # 周二放假
    # 11-23 周一 a；11-25 周三（跳过周二）-> b，不是 c
    assert routing.current_oncall(rot, _utc(2026, 11, 23, 2, 0), holidays=hol)["member"] == "a"
    assert routing.current_oncall(rot, _utc(2026, 11, 25, 2, 0), holidays=hol)["member"] == "b"


def test_workdays_only_calendar_intervals_span_weekend():
    rot = {"name": "sre", "members": ["a", "b"], "start_date": "2026-11-27",
           "handoff_time": "09:00", "period_unit": "day", "period_count": 1,
           "workdays_only": True}
    d0 = datetime(2026, 11, 27, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    shifts = routing.shifts_between(rot, d0, d0 + timedelta(days=4))
    # 周五 09:00 -> 周一 09:00 是一个连续班次（跨过周末）
    first = shifts[0]
    assert first["origin_start"].day == 27 and first["origin_end"].day == 30
    assert first["member"] == "a"
