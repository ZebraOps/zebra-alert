"""D1/D2/D3 验收脚本：对运行中的 ZebraAlert 打真实 HTTP 请求，逐条打印断言结果。

用法：
    python scripts/acceptance.py [base_url]
默认 http://127.0.0.1:4127
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:4127"
PASS, FAIL = "PASS", "FAIL"
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"[{PASS if ok else FAIL}] {name}" + (f" — {detail}" if detail else ""))


def am_payload(status: str, svc: str, env: str, fp: str, alertname: str = "HighErrorRate", sev: str = "critical") -> dict:
    return {
        "version": "4",
        "status": status,
        "alerts": [
            {
                "status": status,
                "labels": {"alertname": alertname, "severity": sev, "service": svc, "env": env,
                           "instance": f"{svc}-1:8080", "namespace": env},
                "annotations": {"summary": f"{svc} 5xx 超过 5%", "description": "过去 5 分钟错误率 7.3%"},
                "startsAt": (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat().replace("+00:00", "Z"),
                "endsAt": "0001-01-01T00:00:00Z",
                "fingerprint": fp,
            }
        ],
    }


def main() -> int:
    c = httpx.Client(base_url=BASE, timeout=10)

    h = c.get("/health").json()
    check("健康检查", h.get("status") == "ok" and h.get("db") is True, str(h))

    # --- D1: 接入 + 去重 ---
    r1 = c.post("/alert/api/ingest/alertmanager", json=am_payload("firing", "go-demo", "prod", "fp-accept-1")).json()
    a1 = r1["results"][0]
    check("Alertmanager 接入 P0", a1["action"] == "ingested" and a1["severity"] == "P0", str(a1))
    alert_id = a1["id"]

    # --- D2: 关联最近变更（go-demo 在 zebra_cicd 有发布记录）---
    check("关联最近变更", a1["related_changes"] >= 1, f"related_changes={a1['related_changes']}")

    r2 = c.post("/alert/api/ingest/alertmanager", json=am_payload("firing", "go-demo", "prod", "fp-accept-1")).json()
    a2 = r2["results"][0]
    check("同指纹去重（不新增行）", a2["action"] == "repeated" and a2["id"] == alert_id, str(a2))

    detail = c.get(f"/alert/api/alerts/{alert_id}").json()
    check("重复次数累加", detail["repeat_count"] == 2, f"repeat_count={detail['repeat_count']}")
    check("时间线有事件", len(detail["events"]) >= 2, f"events={[e['kind'] for e in detail['events']]}")
    check("推送有记录（无 webhook 记 skipped）",
          len(detail["notifications"]) >= 1 and detail["notifications"][0]["status"] in ("skipped", "sent", "failed"),
          f"{detail['notifications'][:1]}")

    # --- D1: 恢复 ---
    r3 = c.post("/alert/api/ingest/alertmanager", json=am_payload("resolved", "go-demo", "prod", "fp-accept-1")).json()
    check("恢复事件", r3["results"][0]["action"] == "resolved", str(r3["results"][0]))
    d3 = c.get(f"/alert/api/alerts/{alert_id}").json()
    check("状态变 resolved 且有 ends_at", d3["status"] == "resolved" and d3["ends_at"] is not None, d3["status"])

    # --- 再触发 = reopen ---
    r4 = c.post("/alert/api/ingest/alertmanager", json=am_payload("firing", "go-demo", "prod", "fp-accept-1")).json()
    check("恢复后再触发 → reopened", r4["results"][0]["action"] == "reopened", str(r4["results"][0]))


    # --- S2: CloudEvents 云事件（阿里云 RDS 主备切换）---
    ce = {
        "specversion": "1.0",
        "id": "evt-acc-rds-001",
        "source": "acs.rds.cn-hefei",
        "type": "com.aliyun.rds.MasterInstanceFailover",
        "subject": "rm-acc001",
        "time": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "severity": "critical",
        "data": {"summary": "RDS 主备切换", "db": "rm-acc001", "environment": "prod"},
    }
    r_ce = c.post("/alert/api/ingest/cloudevents", json=ce).json()["results"][0]
    check("CloudEvents 云事件接入", r_ce["action"] == "ingested" and r_ce["signal_kind"] == "cloud_event", str(r_ce))
    check("云事件实体识别（db）", r_ce["entity"] == "db:rm-acc001", r_ce["entity"])

    r_ce2 = c.post("/alert/api/ingest/cloudevents", json=ce).json()["results"][0]
    check("云事件按 CE id 幂等", r_ce2["action"] == "repeated" and r_ce2["id"] == r_ce["id"], str(r_ce2))

    # --- 中间件事件（Kafka 分区离线）---
    mw = {"id": "evt-acc-kafka-1", "source": "k8s.event", "type": "kafka.PartitionOffline",
          "severity": "warning", "subject": "kafka-prod-3",
          "data": {"service": "kafka-prod", "environment": "prod", "summary": "分区 12 离线"}}
    r_mw = c.post("/alert/api/ingest/cloudevents", json=mw).json()["results"][0]
    check("中间件事件识别", r_mw["signal_kind"] == "middleware_event" and r_mw["severity"] == "P1", str(r_mw))

    # --- 日志异常（Loki ruler 风格，带样本与查询链接）---
    lg = {"id": "evt-acc-log-1", "source": "loki", "type": "log.ORDER_TIMEOUT",
          "severity": "info", "subject": "order-svc",
          "data": {"service": "order-svc", "environment": "prod", "summary": "5 分钟 1200 条超时",
                   "url": "https://grafana/explore?q=ORDER_TIMEOUT"}}
    r_lg = c.post("/alert/api/ingest/cloudevents", json=lg).json()["results"][0]
    check("日志异常接入", r_lg["signal_kind"] == "log_anomaly", str(r_lg))

    # --- 静默 ---
    c.post("/alert/api/silences", json={"matchers": [{"name": "service", "value": "go-demo"}], "minutes": 30, "reason": "验收测试"})
    r5 = c.post("/alert/api/ingest/alertmanager",
                json=am_payload("firing", "go-demo", "prod", "fp-accept-2", alertname="HighLatency")).json()
    a5 = r5["results"][0]
    check("静默生效（入库但不推）", a5["silenced"] is True, str(a5))

    # --- 通用来源 + P1 路由 ---
    r6 = c.post("/alert/api/ingest/generic", json={"name": "QueueBacklog", "severity": "warning",
                                                   "service": "order-svc", "environment": "staging",
                                                   "summary": "队列积压 1200"}).json()
    check("通用来源 P1 接入", r6["results"][0]["severity"] == "P1", str(r6["results"][0]))

    # --- 确认 ---
    ack = c.post(f"/alert/api/alerts/{alert_id}/ack", json={"actor": "daming"}).json()
    check("确认落库", ack.get("ok") is True and ack.get("ack_by") == "daming", str(ack))

    # --- 升级：造一条 20 分钟前的 P0，未确认 ---
    old = datetime.now(timezone.utc) - timedelta(minutes=20)
    r7 = c.post("/alert/api/ingest/generic", json={"name": "DiskFull", "severity": "critical",
                                                   "service": "db-01", "environment": "prod",
                                                   "summary": "磁盘 96%",
                                                   "starts_at": old.isoformat()}).json()
    esc = c.post("/alert/api/escalate/run?minutes=10").json()
    check("P0 未确认自动升级", r7["results"][0]["id"] in esc["escalated"], f"escalated={esc['escalated']}")

    # --- 统计 ---
    st = c.get("/alert/api/stats").json()
    check("统计接口可用", "open" in st and "last_24h" in st, f"open={st['open']} unacked={st['unacked']}")

    lst = c.get("/alert/api/alerts?status=firing&limit=20").json()["items"]
    check("列表可查", len(lst) >= 2, f"{len(lst)} 条 firing")

    ok = sum(1 for _, o, _ in results if o)
    print(f"\n=== {ok}/{len(results)} 通过 ===")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
