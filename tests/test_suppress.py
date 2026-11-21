"""父告警抑制的判定规则：改错了要么漏抑制（刷屏），要么误抑制（漏故障）。"""
from app import suppress


def _parent(host, sev="P0", pid=1):
    return {"id": pid, "name": "NodeDown", "severity": sev, "entity_kind": "host", "entity_id": host, "status": "firing"}


def test_child_matched_by_host_label():
    child = {"id": 2, "entity_kind": "pod", "entity_id": "api-1", "status": "firing", "labels": {"host": "node-1"}}
    assert suppress.match_parent(child, [_parent("node-1")])["id"] == 1


def test_child_matched_by_node_label():
    child = {"id": 3, "entity_kind": "service", "entity_id": "api", "status": "firing", "labels": {"node": "node-1"}}
    assert suppress.match_parent(child, [_parent("node-1")])["id"] == 1


def test_no_label_no_suppression():
    """没有 host 标签就不抑制——误抑制会让人漏掉真故障。"""
    child = {"id": 4, "entity_kind": "pod", "entity_id": "api-1", "status": "firing", "labels": {}}
    assert suppress.match_parent(child, [_parent("node-1")]) is None


def test_different_host_not_suppressed():
    child = {"id": 5, "entity_kind": "pod", "entity_id": "api-1", "status": "firing", "labels": {"host": "node-2"}}
    assert suppress.match_parent(child, [_parent("node-1")]) is None


def test_self_not_suppressed():
    """同一条实体不算父子，避免自己压自己。"""
    parent = _parent("node-1")
    assert suppress.match_parent(parent, [parent]) is None


def test_most_severe_parent_wins():
    child = {"id": 6, "entity_kind": "pod", "entity_id": "api-1", "status": "firing", "labels": {"host": "node-1"}}
    parents = [_parent("node-1", "P2", pid=10), _parent("node-1", "P0", pid=11)]
    assert suppress.match_parent(child, parents)["id"] == 11
