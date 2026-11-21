"""推送与路由（D3）。

设计取舍：
- 只有 P0/P1 立即推；P2 不推（留给摘要），避免把群变成流水账。
- 同一告警在 repeat_minutes 内不重复推（靠 notified_at 判断）。
- 没有配置 webhook 时**不报错**，落一条 status=skipped 的通知记录——本地开发和演示栈默认就是这样。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timezone

import httpx

from .config import settings

log = logging.getLogger("zebraalert.notify")

SEV_ICON = {"P0": "🔴", "P1": "🟠", "P2": "🔵"}


def route_for(severity: str) -> dict:
    return settings.routes.get(severity, {"targets": []})


def _within_repeat_window(row: dict) -> bool:
    notified = row.get("notified_at")
    if not notified:
        return False
    delta = (datetime.now(timezone.utc) - notified).total_seconds() / 60
    return delta < settings.repeat_minutes


def should_notify(row: dict, kind: str) -> tuple[bool, str]:
    """kind: firing | resolved | escalated"""
    if row.get("silenced_until") and row["silenced_until"] > datetime.now(timezone.utc):
        return False, "silenced"
    # 抖动：反复恢复又触发的告警不再立即推，只进每日摘要。
    # 理由：抖动告警的处置方式不是「再推一次」，而是「去修那条规则」。
    # 被父告警压住的子告警：整批一起报没有意义，交给父告警那条消息说清楚
    if row.get("suppressed_by") and kind != "resolved":
        return False, "suppressed_by_parent"
    if row.get("flapping") and kind != "resolved":
        return False, "flapping"
    # P2 不进即时推送：先判 defer，再看路由（历史上这里判反了，P2 会被判成 no-route）
    if row["severity"] == "P2" and kind != "resolved":
        return False, "P2-deferred-to-digest"
    cfg = route_for(row["severity"])
    if not cfg.get("targets"):
        return False, f"no-route-for-{row['severity']}"
    if kind == "firing" and _within_repeat_window(row):
        return False, "repeat-window"
    return True, ""


def build_text(row: dict, kind: str) -> str:
    icon = SEV_ICON.get(row["severity"], "•")
    service = row.get("service") or "-"
    env = row.get("environment") or "-"
    if kind == "resolved":
        head = f"{icon} **已恢复**｜{row['severity']} {service} / {env}"
    elif kind == "escalated":
        head = f"⏫ **升级（未确认）**｜{row['severity']} {service} / {env}"
    else:
        head = f"{icon} **{row['severity']} 告警**｜{service} / {env}"

    lines = [head, f"**{row['name']}**", row.get("summary") or ""]
    if row.get("description"):
        lines.append(row["description"])

    start = row["starts_at"].astimezone().strftime("%m-%d %H:%M")
    meta = f"首次 {start} · 重复 {row.get('repeat_count', 1)} 次 · 编号 #{row['id']}"
    if row.get("silenced_until"):
        meta += " · 已静默"
    lines.append(meta)

    changes = row.get("related_changes") or []
    if changes:
        c = changes[0]
        lines.append(
            f"最近变更：#{c['task_id']} {c.get('deployment') or c.get('project') or '-'} "
            f"{c.get('version') or ''} ({c.get('status')}) @ {c.get('environment') or '-'}"
        )
    return "\n".join([x for x in lines if x])


def feishu_sign(secret: str, ts: int) -> str:
    key = f"{ts}\n{secret}".encode("utf-8")
    digest = hmac.new(key, b"", digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def send_feishu(text: str, at_all: bool = False) -> tuple[bool, str]:
    webhook = settings.feishu_webhook
    if not webhook:
        return False, "no webhook configured"
    body: dict = {"msg_type": "text", "content": {"text": ("@所有人 " if at_all else "") + text}}
    if settings.feishu_secret:
        ts = int(time.time())
        body["timestamp"] = str(ts)
        body["sign"] = feishu_sign(settings.feishu_secret, ts)
    try:
        with httpx.Client(timeout=8) as client:
            resp = client.post(webhook, json=body)
        data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        if resp.status_code == 200 and data.get("code") in (0, None):
            return True, ""
        return False, f"http={resp.status_code} body={resp.text[:200]}"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)[:200]


def deliver(row: dict, kind: str) -> list[dict]:
    """按路由推送并落库结果。返回每条通道的结果，便于接口直接回显。"""
    from . import store  # 局部导入避免循环

    cfg = route_for(row["severity"])
    results: list[dict] = []
    text = build_text(row, kind)
    for target in cfg.get("targets") or []:
        channel = target.split(":", 1)[0]
        if channel != "feishu":
            store.record_notification(int(row["id"]), channel, target, "skipped", "unsupported channel", {"text": text})
            results.append({"channel": channel, "status": "skipped", "error": "unsupported channel"})
            continue
        ok, err = send_feishu(text, at_all=bool(cfg.get("at_all")) and kind != "resolved")
        status = "sent" if ok else ("skipped" if "no webhook" in err else "failed")
        store.record_notification(int(row["id"]), channel, target, status, err, {"text": text})
        if ok:
            store.mark_notified(int(row["id"]))
            store.add_event(int(row["id"]), "notified", "", {"kind": kind, "channel": channel})
        results.append({"channel": channel, "status": status, "error": err})
    return results


def send_digest(rows: list[dict]) -> dict:
    """P2 摘要（可选，默认不启用）。"""
    if not rows:
        return {"sent": 0}
    lines = [f"🔵 **P2 摘要**（{len(rows)} 条）"]
    for r in rows[:20]:
        lines.append(f"- {r['service'] or '-'} / {r['environment'] or '-'}：{r['name']}")
    ok, err = send_feishu("\n".join(lines))
    return {"sent": len(rows) if ok else 0, "error": err}
