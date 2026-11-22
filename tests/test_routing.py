"""路由匹配与值班轮换：配错了要么没人收、要么全群轰炸。"""
from datetime import date, datetime, timezone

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
