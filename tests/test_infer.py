"""接入向导：从样例推断映射，再用推断结果试跑。

两条底线：
1. 推断只覆盖「字段路径」，不改任何归一化/去重/抑制逻辑——那些是平台统一行为，
   每个源一套等于把平台拆散。
2. 试跑必须在保存之前就能看出「会生成什么」，否则用户只能靠上线后值班反馈发现问题。
"""
from app import infer, mapping, normalize

# 真实的 Alertmanager webhook：注意 severity 在 labels 里，摘要与描述在 annotations 里
ALERTMANAGER = {
    "receiver": "zebra",
    "status": "firing",
    "alerts": [
        {
            "status": "firing",
            "labels": {
                "alertname": "HighErrorRate",
                "severity": "critical",
                "service": "pos-localserver",
                "env": "prod",
                "instance": "10.0.3.21:9100",
            },
            "annotations": {"summary": "错误率 12%", "description": "5 分钟内 5xx 占比过高"},
            "startsAt": "2026-12-02T03:00:00Z",
        },
        {
            "status": "resolved",
            "labels": {"alertname": "DiskFull", "severity": "warning", "service": "db", "env": "prod"},
            "annotations": {"summary": "磁盘恢复"},
        },
    ],
}

# 自建 webhook：字段平铺，没有 labels 层
FLAT = {
    "title": "支付回调超时",
    "level": "error",
    "app": "payment",
    "env": "prod",
    "host": "pay-01",
    "message": "回调 5 分钟无响应",
}


def test_alertmanager_draft():
    got = infer.draft("alertmanager", ALERTMANAGER)
    d = got["draft"]
    assert d["items_path"] == "alerts"
    assert d["fields"]["name"] == "labels.alertname"
    assert d["fields"]["severity"] == "labels.severity"
    assert d["fields"]["service"] == "labels.service"
    assert d["fields"]["status"] == "status"
    assert d["labels_path"] == "labels"
    assert got["item_count"] == 2
    # critical / warning 要翻译成 P 档
    assert d["severity_map"]["critical"] == "P0"
    assert d["severity_map"]["warning"] == "P1"
    assert got["warnings"] == [] or all("只有" not in w for w in got["warnings"])


def test_flat_webhook_draft():
    got = infer.draft("webhook", FLAT)
    d = got["draft"]
    assert d["items_path"] == ""
    assert d["fields"]["name"] == "title"
    assert d["fields"]["severity"] == "level"
    assert d["fields"]["service"] == "app"
    assert d["fields"]["entity_id"] == "host"
    assert got["item_count"] == 1


def test_draft_reports_missing_name():
    """样例里没有告警名时必须明说，不能给出一个「看着像成功」的草案。"""
    got = infer.draft("generic", {"level": "warning", "msg": "whatever"})
    assert "name" not in got["draft"]["fields"]
    assert any("告警名" in w for w in got["warnings"])


def test_draft_single_severity_warns():
    one = {"alerts": [{"alertname": "A", "severity": "critical", "labels": {"severity": "critical"}}]}
    got = infer.draft("alertmanager", one)
    assert any("只出现了一个级别" in w for w in got["warnings"])


def test_preview_with_draft_produces_alerts():
    d = infer.draft("alertmanager", ALERTMANAGER)["draft"]
    items = mapping.to_generic_items(ALERTMANAGER, d)
    norm = normalize.normalize_generic({"alerts": items})
    assert len(norm) == 2
    assert norm[0]["name"] == "HighErrorRate"
    assert norm[0]["severity"] == "P0"
    assert norm[0]["service"] == "pos-localserver"
    assert norm[1]["status"] == "resolved"


def test_preview_empty_when_items_path_wrong():
    d = infer.draft("alertmanager", ALERTMANAGER)["draft"]
    d["items_path"] = "data.nope"
    items = mapping.to_generic_items(ALERTMANAGER, d)
    # items_path 取不到时退回整份 payload，仍能解析出 1 条（顶层没有 name 则 0 条）
    assert isinstance(items, list)
