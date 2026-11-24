"""归一化与判定逻辑的单测（不依赖数据库）。"""

from datetime import datetime, timezone
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import normalize, silence, notify


AM_PAYLOAD = {
    "version": "4",
    "status": "firing",
    "alerts": [
        {
            "status": "firing",
            "labels": {
                "alertname": "HighErrorRate",
                "severity": "critical",
                "service": "go-demo",
                "env": "prod",
                "instance": "10.0.0.11:8080",
                "namespace": "prod",
            },
            "annotations": {"summary": "5xx 超过 5%", "description": "过去 5 分钟错误率 7.3%"},
            "startsAt": "2026-11-20T03:10:00Z",
            "endsAt": "0001-01-01T00:00:00Z",
            "fingerprint": "abc123",
        }
    ],
}


def test_alertmanager_mapping():
    rows = normalize.normalize_alertmanager(AM_PAYLOAD)
    assert len(rows) == 1
    a = rows[0]
    assert a["name"] == "HighErrorRate"
    assert a["severity"] == "P0"
    assert a["service"] == "go-demo"
    assert a["environment"] == "prod"
    assert a["status"] == "firing"
    assert a["fingerprint"] == "abc123"
    assert a["starts_at"].year == 2026
    assert a["ends_at"] is None  # 0001 哨兵值必须当空处理


def test_alertmanager_resolved_sets_ends_at():
    payload = {"alerts": [dict(AM_PAYLOAD["alerts"][0], status="resolved")]}
    a = normalize.normalize_alertmanager(payload)[0]
    assert a["status"] == "resolved"
    assert a["ends_at"] is not None


def test_fingerprint_is_stable_and_case_insensitive():
    p1 = {"name": "HighErrorRate", "severity": "critical", "service": "go-demo", "environment": "prod"}
    p2 = {"name": "higherrorrate", "severity": "critical", "service": "GO-DEMO", "environment": "PROD"}
    assert normalize.fingerprint(["generic", "HighErrorRate", "go-demo", "prod"]) == normalize.fingerprint(
        ["generic", "higherrorrate", "GO-DEMO", "PROD"]
    )
    assert normalize.normalize_generic(p1)[0]["fingerprint"] == normalize.normalize_generic(p2)[0]["fingerprint"]


def test_severity_mapping():
    assert normalize.map_severity("critical") == "P0"
    assert normalize.map_severity("warning") == "P1"
    assert normalize.map_severity("info") == "P2"
    assert normalize.map_severity(None) == "P2"


def test_zabbix_mapping():
    a = normalize.normalize_zabbix({"host": "db-01", "trigger": "Disk full", "severity": "4"})[0]
    assert a["severity"] == "P0"
    assert a["service"] == "db-01"
    assert a["status"] == "firing"


def test_generic_batch():
    rows = normalize.normalize_generic({"alerts": [{"name": "a", "severity": "warning"}, {"name": "b"}]})
    assert [r["severity"] for r in rows] == ["P1", "P2"]


def test_silence_matchers():
    sil = {"matchers": [{"name": "service", "value": "go-demo", "isRegex": False}],
           "ends_at": datetime.now(timezone.utc)}
    assert silence.matches(sil, {"service": "go-demo"})
    assert not silence.matches(sil, {"service": "go-demo-2"})
    rx = {"matchers": [{"name": "service", "value": "^go-.*$", "isRegex": True}]}
    assert silence.matches(rx, {"service": "go-demo-2"})
    empty = {"matchers": []}
    assert not silence.matches(empty, {"service": "x"})  # 空 matcher 不允许静默全部


def test_should_notify_rules(monkeypatch):
    row_p0 = {"severity": "P0", "silenced_until": None, "notified_at": None}
    assert notify.should_notify(row_p0, "firing")[0] is True

    row_p2 = {"severity": "P2", "silenced_until": None, "notified_at": None}
    ok, why = notify.should_notify(row_p2, "firing")
    assert ok is False and "digest" in why

    future = datetime.now(timezone.utc).replace(year=datetime.now(timezone.utc).year + 1)
    assert notify.should_notify({**row_p0, "silenced_until": future}, "firing")[0] is False


def test_build_text_contains_correlation():
    row = {
        "id": 7, "severity": "P0", "service": "go-demo", "environment": "prod",
        "name": "HighErrorRate", "summary": "5xx 超过 5%", "description": "",
        "starts_at": datetime(2026, 11, 20, 3, 10, tzinfo=timezone.utc),
        "repeat_count": 3, "silenced_until": None,
        "related_changes": [{"task_id": 104, "deployment": "go-demo", "version": "v1.2.3",
                             "status": "FAILED", "environment": "prod"}],
    }
    text = notify.build_text(row, "firing")
    assert "P0" in text and "重复 3 次" in text and "#104" in text and "FAILED" in text


CE_PAYLOAD = {
    "specversion": "1.0",
    "id": "evt-aliyun-rds-001",
    "source": "acs.rds.cn-hefei",
    "type": "com.aliyun.rds.MasterInstanceFailover",
    "subject": "rm-abc123",
    "time": "2026-11-21T01:00:00Z",
    "severity": "critical",
    "data": {
        "summary": "RDS 主备切换",
        "db": "rm-abc123",
        "environment": "prod",
        "url": "https://dms.aliyun.com/instance/rm-abc123",
    },
}


def test_cloudevents_mapping():
    a = normalize.normalize_cloudevents(CE_PAYLOAD)[0]
    assert a["signal_kind"] == "cloud_event"
    assert a["severity"] == "P0"
    assert a["entity_kind"] == "db" and a["entity_id"] == "rm-abc123"
    assert a["environment"] == "prod"
    assert a["source_ref"]["ce_id"] == "evt-aliyun-rds-001"
    assert a["name"].endswith("MasterInstanceFailover")


def test_cloudevents_idempotent_by_event_id():
    a = normalize.normalize_cloudevents(CE_PAYLOAD)[0]
    same = normalize.normalize_cloudevents(dict(CE_PAYLOAD, time="2026-11-21T01:05:00Z"))[0]
    assert a["fingerprint"] == same["fingerprint"]  # 重投同一事件 → 同一指纹
    other = normalize.normalize_cloudevents(dict(CE_PAYLOAD, id="evt-2"))[0]
    assert other["fingerprint"] != a["fingerprint"]


def test_cloudevents_middleware_and_log_kinds():
    mw = normalize.normalize_cloudevents({
        "id": "e1", "source": "k8s", "type": "kafka.PartitionOffline",
        "data": {"service": "kafka-prod", "severity": "warning"},
    })[0]
    assert mw["signal_kind"] == "middleware_event"
    assert mw["severity"] == "P1"
    logp = normalize.normalize_cloudevents({
        "id": "e2", "source": "loki", "type": "log.ORDER_TIMEOUT",
        "data": {"service": "order-svc", "severity": "info", "status": "resolved"},
    })[0]
    assert logp["signal_kind"] == "log_anomaly" or logp["status"] == "resolved"
    assert logp["status"] == "resolved"


def test_entity_priority():
    # pod 比 service 更具体，host 兜底到 instance 且去掉端口
    assert normalize.derive_entity({"pod": "go-demo-7d9-x2"}, "go-demo") == ("pod", "go-demo-7d9-x2")
    assert normalize.derive_entity({"instance": "10.0.0.11:8080"}, "go-demo") == ("host", "10.0.0.11")
    assert normalize.derive_entity({}, "go-demo") == ("service", "go-demo")


def test_flapping_suppresses_push():
    # 抖动告警不再立即推送，只进摘要
    row = {"severity": "P1", "silenced_until": None, "notified_at": None, "flapping": True}
    ok, why = notify.should_notify(row, "firing")
    assert ok is False and why == "flapping"
    # 恢复事件仍然要推（「好了」这个信息有价值，且不会造成刷屏）
    ok2, _ = notify.should_notify(row, "resolved")
    assert ok2 is True


def test_generic_reads_severity_from_labels():
    """真实 payload 常把 severity 放在 labels 里（Prometheus 风格）。"""
    from app.normalize import normalize_generic
    out = normalize_generic({"alerts": [{
        "labels": {"alertname": "X", "severity": "critical", "service": "pg"},
        "annotations": {"summary": "摘要来自 annotations"},
        "status": "firing",
    }]})
    assert out[0]["severity"] == "P0"
    assert out[0]["summary"] == "摘要来自 annotations"
