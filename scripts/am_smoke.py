"""真实 Alertmanager 联调（不是造 payload，是真的让 AM 发 webhook）。

为什么要有这个脚本：
ZebraAlert 的 normalize 一直是按「我以为 AM 会发什么」写的。只有让真的
Alertmanager 跑一次 firing → repeat → resolved 的完整生命周期，才能证明：
  * 标签/注解字段对的（severity→P0/P1、annotation→summary、instance→entity）
  * 同一条告警的 repeat 是 repeated 而不是新告警
  * resolved 能把原来那条关掉，而不是新建一条「出生即恢复」的记录

用法：
    python scripts/am_smoke.py                       # 默认打 127.0.0.1:9093 和 :4127
    ZEBRA_AM_URL=... ZEBRA_ALERT_URL=... python scripts/am_smoke.py

前置：一个 alertmanager 容器，receiver 指向 /alert/api/ingest/alertmanager、
send_resolved: true、group_wait 1s、repeat_interval 1m（见 docs/am-local.md）。
"""
from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timedelta, timezone

import httpx

AM = os.getenv("ZEBRA_AM_URL", "http://127.0.0.1:9093").rstrip("/")
ALERT = os.getenv("ZEBRA_ALERT_URL", "http://127.0.0.1:4127").rstrip("/")
NAME = os.getenv("ZEBRA_SMOKE_ALERT", "AmSmokeDiskFull")

LABELS = {
    "alertname": NAME,
    "severity": "warning",
    "service": "storage",
    "instance": "smoke-node:9100",
    "env": "prod",
    "cluster": "smoke",
}


def ts(delta_minutes: int = 0) -> str:
    t = datetime.now(timezone.utc) + timedelta(minutes=delta_minutes)
    return t.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def push(ends_at: str | None = None, summary: str = "磁盘使用率 92%") -> None:
    item: dict = {"labels": LABELS, "annotations": {"summary": summary}, "startsAt": ts(-5)}
    if ends_at:
        item["endsAt"] = ends_at
    r = httpx.post(f"{AM}/api/v2/alerts", json=[item], timeout=15)
    r.raise_for_status()


def wait_alert(timeout: int = 45) -> list[dict]:
    """等 ZebraAlert 里出现这条告警，返回它的行。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            rows = httpx.get(f"{ALERT}/alert/api/alerts", params={"limit": 50}, timeout=10).json()
            items = rows.get("items") or rows if isinstance(rows, list) else rows.get("items", [])
            hit = [a for a in items if a.get("name") == NAME]
            if hit:
                return hit
        except Exception:  # noqa: BLE001
            pass
        time.sleep(3)
    return []


def main() -> int:
    fails: list[str] = []

    print(f"[1/3] firing  → {AM} → {ALERT}")
    push()
    rows = wait_alert()
    if not rows:
        print("  ❌ ZebraAlert 没收到（检查 AM receiver URL / X-Alert-Token）")
        return 1
    a = max(rows, key=lambda r: r["id"])
    print(f"  ✅ id={a['id']} severity={a['severity']} service={a['service']} "
          f"entity={a['entity_kind']}/{a['entity_id']} signal={a.get('signal_kind')}")
    if a["severity"] not in ("P1", "P2"):
        fails.append(f"severity 映射异常：warning → {a['severity']}（期望 P1/P2）")
    if a["service"] != "storage":
        fails.append(f"service 丢失：{a['service']}")
    if a["entity_id"] != "smoke-node":
        fails.append(f"entity 推断异常：{a['entity_kind']}/{a['entity_id']}")

    print("[2/3] 等 AM repeat（默认 1 分钟）→ 应计 repeated 而不是新告警")
    before = int(a.get("repeat_count") or 0)
    time.sleep(70)
    rows2 = wait_alert(20)
    a2 = max(rows2, key=lambda r: r["id"]) if rows2 else a
    if len({r["id"] for r in rows2}) > 1:
        fails.append(f"repeat 建了新告警：{[r['id'] for r in rows2]}")
    if int(a2.get("repeat_count") or 0) <= before:
        fails.append(f"repeat_count 没涨（{before} → {a2.get('repeat_count')}）")
    else:
        print(f"  ✅ repeat_count {before} → {a2.get('repeat_count')}")

    print("[3/3] resolved（endsAt 在过去）→ 应关掉原行")
    push(ends_at=ts(-1), summary="已恢复")
    deadline = time.time() + 60
    resolved = False
    while time.time() < deadline:
        rows3 = wait_alert(10)
        if rows3 and all(r["status"] == "resolved" for r in rows3):
            resolved = True
            break
        time.sleep(3)
    if not resolved:
        fails.append("resolved 没有关闭原告警")
    else:
        print(f"  ✅ status=resolved（行数仍为 {len(rows3)}，没有新建）")
    if rows3 and len(rows3) > 1:
        fails.append(f"resolved 之后出现 {len(rows3)} 行同名告警（标签漂移或指纹不一致）")

    print()
    if fails:
        print("❌ 失败：")
        for f in fails:
            print("  -", f)
        return 1
    print("✅ Alertmanager 真实链路通过（firing / repeat / resolved）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
