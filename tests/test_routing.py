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


def test_rotation_advances_by_day():
    rot = {"name": "sre", "members": ["a", "b", "c"], "start_date": "2026-11-20"}
    d0 = datetime(2026, 11, 20, 3, tzinfo=timezone.utc)
    d1 = datetime(2026, 11, 21, 3, tzinfo=timezone.utc)
    assert routing.current_oncall(rot, d0)["member"] == "a"
    assert routing.current_oncall(rot, d1)["member"] == "b"


def test_rotation_service_then_default():
    rots = [{"name": "default", "members": ["d"]}, {"name": "pg", "members": ["p"]}]
    assert routing.oncall_for_service("pg", rots)["member"] == "p"
    assert routing.oncall_for_service("api", rots)["member"] == "d"
    assert routing.oncall_for_service("api", []) is None
