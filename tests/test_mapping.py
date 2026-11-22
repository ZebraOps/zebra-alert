"""字段映射：翻译错了会把告警塞进错误的服务，比接不进来更麻烦。"""
from app import mapping

MAP = {
    "items_path": "data.alerts",
    "fields": {
        "name": "alertName|name",
        "severity": "level|severity",
        "service": "labels.service|service",
        "environment": "labels.env",
        "entity_id": "labels.instance",
        "status": "status",
    },
    "labels_path": "labels",
    "severity_map": {"critical": "P0", "warning": "P1"},
    "defaults": {"severity": "P2"},
}


def test_pick_supports_nested_and_fallback():
    payload = {"a": {"b": 1}, "c": 2}
    assert mapping.pick(payload, "a.b") == 1
    assert mapping.pick(payload, "x.y|c") == 2
    assert mapping.pick(payload, "x.y") is mapping.MISSING


def test_items_path_batch():
    payload = {"data": {"alerts": [{"name": "A"}, {"name": "B"}]}}
    items = mapping.to_generic_items(payload, {"items_path": "data.alerts", "fields": {"name": "name"}})
    assert [i["name"] for i in items] == ["A", "B"]


def test_severity_map_and_default():
    payload = {"data": {"alerts": [
        {"alertName": "A", "level": "critical"},
        {"alertName": "B", "level": "warning"},
        {"alertName": "C"},
    ]}}
    items = mapping.to_generic_items(payload, MAP)
    assert [i["severity"] for i in items] == ["P0", "P1", "P2"]


def test_status_only_explicit_resolve():
    payload = {"data": {"alerts": [
        {"alertName": "A", "status": "firing"},
        {"alertName": "B", "status": "ok"},
        {"alertName": "C", "status": ""},
    ]}}
    items = mapping.to_generic_items(payload, MAP)
    assert [i["status"] for i in items] == ["firing", "resolved", "firing"]


def test_labels_copied_for_entity_and_silence():
    payload = {"data": {"alerts": [{"alertName": "A", "labels": {"service": "api", "env": "prod", "host": "n1"}}]}}
    items = mapping.to_generic_items(payload, MAP)
    assert items[0]["labels"]["host"] == "n1"
    assert items[0]["service"] == "api"


def test_item_without_name_dropped():
    """没有名字的条目无法去重，直接丢弃——宁可少接，也不制造无名告警。"""
    payload = {"data": {"alerts": [{"level": "critical"}]}}
    assert mapping.to_generic_items(payload, MAP) == []
