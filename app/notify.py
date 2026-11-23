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
    body: dict = {"msg_type": "text", "content": {"text": at_prefix + text}}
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


def _mentions_for(member: str, kind: str) -> list[tuple[str, str]]:
    """值班人 → [(external_id, name)]。查不到绑定就返回空：**宁可只发纯文本，也不 @ 错人**。"""
    if not member:
        return []
    # 只有飞书认 <at>；其他通道保持纯文本
    channel_key = "feishu" if kind == "feishu" else kind
    try:
        from . import store as _store
        eid = _store.contact_lookup(member, channel_key)
    except Exception:  # noqa: BLE001 —— 绑定表查不到不影响发消息
        return []
    return [(eid, member)] if eid else []


def _at_tag(external_id: str, name: str) -> str:
    """飞书文本消息的 @ 语法：<at user_id="ou_xxx">名字</at>。
    user_id="all" 是 @所有人。注意它必须出现在 text 里，飞书才会真的弹出提醒。"""
    return f'<at user_id="{external_id}">{name}</at>'


def send_channel(channel: dict, text: str, at_all: bool = False,
                 mentions: list[tuple[str, str]] | None = None) -> tuple[bool, str]:
    """按通道类型发送。channel 来自 alert_channels 表。

    - feishu ：config.webhook（缺省用全局 ZEBRA_ALERT_FEISHU_WEBHOOK）
    - webhook：config.url，POST {"text": ...}，供企业微信/钉钉/自建网关接入
    - log    ：只落库不发送，用来验证路由是否命中而又不打扰人
    """
    kind = str(channel.get("kind") or "feishu")
    cfg = channel.get("config") or {}
    # 只有飞书认 <at> 语法；webhook/log 保持纯文本（原文里已有「当前值班：X」）
    at_prefix = ""
    if kind == "feishu":
        if at_all:
            at_prefix = _at_tag("all", "所有人") + " "
        if mentions:
            at_prefix += "".join(_at_tag(eid, nm) + " " for eid, nm in mentions if eid)
    if kind == "log":
        return True, "log-only"
    if kind == "webhook":
        url = str(cfg.get("url") or "").strip()
        if not url:
            return False, "webhook channel 缺少 config.url"
        payload = {"text": at_prefix + text}
        if cfg.get("payload_template") == "feishu":
            payload = {"msg_type": "text", "content": {"text": at_prefix + text}}
        try:
            with httpx.Client(timeout=8) as client:
                resp = client.post(url, json=payload, headers=cfg.get("headers") or {})
            return (resp.status_code < 400), ("" if resp.status_code < 400 else f"http={resp.status_code}")
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)[:200]

    # feishu
    webhook = str(cfg.get("webhook") or settings.feishu_webhook or "").strip()
    if not webhook:
        return False, "no webhook configured"
    body: dict = {"msg_type": "text", "content": {"text": at_prefix + text}}
    secret = str(cfg.get("secret") or settings.feishu_secret or "")
    if secret:
        ts = int(time.time())
        body["timestamp"] = str(ts)
        body["sign"] = feishu_sign(secret, ts)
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
    """按「路由 → 通道」推送并逐条落库。返回每条通道的结果，便于接口直接回显。

    找不到任何匹配路由时退回默认通道（settings 里的全局 webhook）：
    宁可发到一个保底的地方，也不要因为「路由没配」让人彻底收不到。
    """
    from . import routing, store  # 局部导入避免循环

    text = build_text(row, kind)
    routes = store.list_routes()
    names, route_name = routing.pick_channels(row, routes)
    channels = store.channels_by_names(names) if names else []
    used_route = route_name
    if not channels:
        channels = [{"name": "default", "kind": "feishu", "config": {}}]
        used_route = used_route or "fallback-default"

    oncall = routing.oncall_for_service(str(row.get("service") or ""), store.list_rotations(),
                                       store.list_overrides(), holidays=store.holiday_map())
    oncall_member = str((oncall or {}).get("member") or "")
    if oncall_member:
        text += f"\n当前值班：{oncall_member}（{oncall.get('rotation')}）"

    at_all = bool(str(row.get("severity")) == "P0" and kind != "resolved")
    results: list[dict] = []
    for ch in channels:
        name = str(ch.get("name") or "unnamed")
        mentions = _mentions_for(oncall_member, str(ch.get("kind") or "feishu"))
        ok, err = send_channel(ch, text, at_all=at_all, mentions=mentions)
        status = "sent" if ok else ("skipped" if ("no webhook" in err or "log-only" in err) else "failed")
        store.record_notification(int(row["id"]), name, str(ch.get("kind") or ""), status, err,
                                  {"text": text, "route": used_route})
        if ok:
            store.mark_notified(int(row["id"]))
            store.add_event(int(row["id"]), "notified", "",
                            {"kind": kind, "channel": name, "route": used_route,
                             "oncall": (oncall or {}).get("member") or ""})
        results.append({"channel": name, "route": used_route, "status": status, "error": err,
                        "oncall": (oncall or {}).get("member") or ""})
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


def send_shift_change(rotation_name: str, member: str, start, end, reason: str = "",
                      removed: int = 0) -> list[dict]:
    """值班变更通知：改班/换班之后告诉被改到的那个人。

    走和告警同一个通道层（路由命中的通道），但用一条固定文案——
    改班不是告警，不该触发告警的路由/抑制逻辑。
    """
    from . import store as _store
    text = (
        f"🗓 值班变更 | {rotation_name}\n"
        f"{member} 值 {start:%m-%d %H:%M} → {end:%m-%d %H:%M}"
        + (f"\n原因：{reason}" if reason else "")
        + (f"\n（覆盖了 {removed} 条原有安排）" if removed else "")
    )
    results = []
    for ch in _store.list_channels() or []:
        if not ch.get("enabled", True):
            continue
        ok, err = send_channel(ch, text, mentions=_mentions_for(member, str(ch.get("kind") or "feishu")))
        results.append({"channel": ch.get("name"), "ok": ok, "error": err})
        # 值班变更不是告警（alert_id=None），但必须进推送表：
        # 通道健康度如果只统计告警推送，值班那条链路挂了你永远看不到。
        try:
            _store.record_notification(None, str(ch.get("name") or ""), "shift", 
                                       "sent" if ok else "failed", err or "",
                                       {"rotation": rotation_name, "member": member}, kind="shift")
        except Exception as exc:  # noqa: BLE001
            log.warning("推送记录写入失败 kind=shift err=%s", exc)
        if not ok:
            log.warning("值班变更推送失败 channel=%s err=%s", ch.get("name"), err)
    return results
