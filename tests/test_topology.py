"""拓扑影响面计算的纯函数：匹配错了会指向错误的服务，比不显示更糟。"""
from app import topology

SNAP = {
    "nodes": [
        {"id": "user", "title": "用户浏览器"},
        {"id": "gw", "title": "Gateway"},
        {"id": "api", "title": "API"},
        {"id": "pg", "title": "PostgreSQL"},
    ],
    # 边 = 调用方向：user→gw→api→pg
    "edges": [
        {"from": "user", "to": "gw"},
        {"from": "gw", "to": "api"},
        {"from": "api", "to": "pg"},
    ],
}


def test_index_builds_both_directions():
    nodes, down, up = topology._index(SNAP)
    assert down["gw"] == {"api"}      # gw 调用 api
    assert up["api"] == {"gw"}        # api 被 gw 调用


def test_reach_transitive():
    _, down, up = topology._index(SNAP)
    assert topology._reach("pg", up) == ["api", "gw", "user"]   # pg 挂了，谁受影响
    assert topology._reach("user", down) == ["api", "gw", "pg"]  # user 依赖谁


def test_match_by_id_and_title():
    nodes, _, _ = topology._index(SNAP)
    assert topology._match_node("api", nodes) == "api"
    assert topology._match_node("gateway", nodes) == "gw"       # title 匹配
    assert topology._match_node("postgres", nodes) == "pg"      # 包含匹配（PostgreSQL）


def test_unmatched_service_returns_none():
    """匹配不上就不要猜：凭空给一个影响面会误导排障方向。"""
    nodes, _, _ = topology._index(SNAP)
    assert topology._match_node("no-such-service", nodes) is None
    assert topology._match_node("", nodes) is None
