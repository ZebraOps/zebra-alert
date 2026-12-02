"""数据访问：告警 upsert / 列表 / 确认 / 静默 / 统计。

upsert 是这套系统的核心：同一个 dedupe_key 只保留一行，
重复送达只增加 repeat_count，恢复时改 status，再次触发则 reopen。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from psycopg2.extras import Json, RealDictCursor

from .db import conn
from . import noise, routing

# 抖动判定：30 分钟内至少 3 次「恢复→再触发」即视为抖动
FLAP_WINDOW_SECONDS = 30 * 60
FLAP_THRESHOLD = 3


def ensure_source(name: str, kind: str) -> int:
    with conn() as c, c.cursor() as cur:
        cur.execute(
            """INSERT INTO alert_source (name, kind) VALUES (%s, %s)
               ON CONFLICT (name) DO UPDATE SET kind = EXCLUDED.kind
               RETURNING id""",
            (name, kind),
        )
        return int(cur.fetchone()[0])


def add_event(alert_id: int, kind: str, actor: str = "", payload: dict | None = None) -> None:
    with conn() as c, c.cursor() as cur:
        cur.execute(
            "INSERT INTO alert_events (alert_id, kind, actor, payload) VALUES (%s, %s, %s, %s)",
            (alert_id, kind, actor, Json(payload or {})),
        )


def record_notification(alert_id: int | None, channel: str, target: str, status: str,
                        error: str = "", payload: dict | None = None, kind: str = "alert") -> None:
    """落一条推送记录。alert_id 为 None 表示这不是告警推送（值班变更/摘要/自检）。

    这张表同时承担两件事：告警的可追溯性，和「这个通道到底还活着吗」。
    所以值班变更这类非告警推送也必须进来，否则通道健康度只统计到一半。
    """
    with conn() as c, c.cursor() as cur:
        cur.execute(
            """INSERT INTO alert_notifications (alert_id, channel, target, status, error, payload, kind)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            (alert_id, channel, target, status, error[:500], Json(payload or {}), kind),
        )


def upsert_alert(source_id: int, a: dict) -> tuple[dict, str]:
    """返回 (行, 动作)。动作：ingested | repeated | resolved | reopened | resolved_repeat"""
    now = datetime.now(timezone.utc)
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "SELECT * FROM alerts WHERE source_id = %s AND dedupe_key = %s FOR UPDATE",
            (source_id, a["fingerprint"]),
        )
        row = cur.fetchone()

        if row is None and a["status"] == "resolved":
            # 「恢复」但这条从来没触发过：不建一条出生即恢复的告警。
            # 真实场景是标签漂移（instance 变了）后 AM 推来一条 resolved，
            # 库里没有对应行；建它只会让「短命告警占比」这类度量失真。
            return {"id": None, "status": "resolved", "name": a["name"],
                    "severity": a["severity"]}, "resolved_unknown"

        if row is None:
            cur.execute(
                """INSERT INTO alerts
                   (source_id, dedupe_key, name, severity, status, service, environment,
                    summary, description, labels, annotations, starts_at, ends_at, last_seen_at,
                    signal_kind, entity_kind, entity_id, source_ref)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   RETURNING *""",
                (
                    source_id, a["fingerprint"], a["name"], a["severity"], a["status"],
                    a["service"], a["environment"], a["summary"], a["description"],
                    Json(a["labels"]), Json(a["annotations"]), a["starts_at"], a["ends_at"], now,
                    a.get("signal_kind") or "unknown", a.get("entity_kind") or "",
                    a.get("entity_id") or "", Json(a.get("source_ref") or {}),
                ),
            )
            new_row = cur.fetchone()
            action = "ingested"
        else:
            if a["status"] == "resolved":
                if row["status"] == "resolved":
                    action = "resolved_repeat"
                    cur.execute(
                        "UPDATE alerts SET last_seen_at=%s, updated_at=%s WHERE id=%s",
                        (now, now, row["id"]),
                    )
                else:
                    action = "resolved"
                    cur.execute(
                        """UPDATE alerts SET status='resolved', ends_at=%s, last_seen_at=%s, updated_at=%s,
                                  last_resolved_at=%s
                           WHERE id=%s""",
                        (a["ends_at"] or now, now, now, now, row["id"]),
                    )
            else:
                action = "reopened" if row["status"] == "resolved" else "repeated"
                # 短时间内反复恢复又触发 = 抖动：累计翻转次数，超过 3 次标记 flapping
                flips = int(row.get("flip_count") or 0)
                if action == "reopened" and row.get("last_resolved_at"):
                    if (now - row["last_resolved_at"]).total_seconds() <= FLAP_WINDOW_SECONDS:
                        flips += 1
                    else:
                        flips = 1  # 隔得久了重新计数，抖动标记会自然消退
                cur.execute(
                    """UPDATE alerts SET flip_count=%s, flapping=(%s >= %s),
                              signal_kind=COALESCE(NULLIF(%s,''), signal_kind),
                              entity_kind=COALESCE(NULLIF(%s,''), entity_kind),
                              entity_id=COALESCE(NULLIF(%s,''), entity_id),
                              status='firing', severity=%s, summary=%s, description=%s,
                              labels=%s, annotations=%s, last_seen_at=%s, repeat_count=repeat_count+1,
                              ends_at=NULL, ack_at=CASE WHEN %s = 'reopened' THEN NULL ELSE ack_at END,
                              ack_by =CASE WHEN %s = 'reopened' THEN NULL ELSE ack_by END,
                              escalated_at=CASE WHEN %s = 'reopened' THEN NULL ELSE escalated_at END,
                              updated_at=%s
                       WHERE id=%s""",
                    (flips, flips, FLAP_THRESHOLD,
                     a.get("signal_kind") or "", a.get("entity_kind") or "", a.get("entity_id") or "",
                     a["severity"], a["summary"], a["description"], Json(a["labels"]),
                     Json(a["annotations"]), now, action, action, action, now, row["id"]),
                )
            cur.execute("SELECT * FROM alerts WHERE id=%s", (row["id"],))
            new_row = cur.fetchone()

    add_event(int(new_row["id"]), "ingested" if action == "ingested" else action, "", {"severity": new_row["severity"]})
    return dict(new_row), action


def get_alert(alert_id: int) -> dict | None:
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT * FROM alerts WHERE id=%s", (alert_id,))
        row = cur.fetchone()
        return dict(row) if row else None


def list_alerts(status: str | None, severity: str | None, service: str | None, limit: int = 100) -> list[dict]:
    clauses, args = [], []
    if status:
        clauses.append("status = %s")
        args.append(status)
    if severity:
        clauses.append("severity = %s")
        args.append(severity)
    if service:
        clauses.append("(service = %s OR service ILIKE %s)")
        args.extend([service, f"%{service}%"])
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    args.append(max(1, min(limit, 500)))
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            f"SELECT * FROM alerts {where} ORDER BY (status='firing') DESC, last_seen_at DESC LIMIT %s",
            args,
        )
        return [dict(r) for r in cur.fetchall()]


def ack(alert_id: int, actor: str) -> dict | None:
    now = datetime.now(timezone.utc)
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "UPDATE alerts SET ack_at=%s, ack_by=%s, updated_at=%s WHERE id=%s RETURNING *",
            (now, actor[:64], now, alert_id),
        )
        row = cur.fetchone()
    if row:
        add_event(alert_id, "acked", actor)
        return dict(row)
    return None


def set_silenced(alert_id: int, until: datetime, actor: str, reason: str) -> dict | None:
    now = datetime.now(timezone.utc)
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "UPDATE alerts SET silenced_until=%s, updated_at=%s WHERE id=%s RETURNING *",
            (until, now, alert_id),
        )
        row = cur.fetchone()
    if row:
        add_event(alert_id, "silenced", actor, {"until": until.isoformat(), "reason": reason})
        return dict(row)
    return None


def mark_notified(alert_id: int) -> None:
    with conn() as c, c.cursor() as cur:
        cur.execute("UPDATE alerts SET notified_at=now(), updated_at=now() WHERE id=%s", (alert_id,))


def mark_escalated(alert_id: int) -> None:
    with conn() as c, c.cursor() as cur:
        cur.execute("UPDATE alerts SET escalated_at=now(), updated_at=now() WHERE id=%s", (alert_id,))


def stale_unacked(minutes: int) -> list[dict]:
    """P0 且未确认、未静默、未升级、已触发超过 N 分钟。"""
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """SELECT * FROM alerts
               WHERE status='firing' AND severity='P0' AND ack_at IS NULL AND escalated_at IS NULL
                 AND (silenced_until IS NULL OR silenced_until < now())
                 AND starts_at < now() - (%s || ' minutes')::interval
               ORDER BY starts_at ASC""",
            (minutes,),
        )
        return [dict(r) for r in cur.fetchall()]


def set_related_changes(alert_id: int, changes: list[dict]) -> None:
    with conn() as c, c.cursor() as cur:
        cur.execute(
            "UPDATE alerts SET related_changes=%s, updated_at=now() WHERE id=%s",
            (Json(changes), alert_id),
        )


def stats() -> dict:
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT * FROM v_alert_24h")
        by_sev = [dict(r) for r in cur.fetchall()]
        cur.execute(
            """SELECT count(*) FILTER (WHERE status='firing') AS open,
                      count(*) FILTER (WHERE status='firing' AND ack_at IS NULL) AS unacked,
                      count(*) FILTER (WHERE status='firing' AND silenced_until > now()) AS silenced
               FROM alerts"""
        )
        head = dict(cur.fetchone())
        cur.execute("SELECT severity, count(*) AS n FROM alerts WHERE status='firing' GROUP BY 1")
        open_by_sev = {r["severity"]: int(r["n"]) for r in cur.fetchall()}
    return {"open": int(head["open"] or 0), "unacked": int(head["unacked"] or 0),
            "silenced": int(head["silenced"] or 0), "open_by_severity": open_by_sev,
            "last_24h": by_sev}


# ---- 静默匹配 ----
def active_silences() -> list[dict]:
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "SELECT * FROM alert_silences WHERE starts_at <= now() AND ends_at >= now() ORDER BY ends_at ASC"
        )
        return [dict(r) for r in cur.fetchall()]


def add_silence(matchers: list[dict], ends_at: datetime, reason: str, actor: str) -> int:
    with conn() as c, c.cursor() as cur:
        cur.execute(
            """INSERT INTO alert_silences (matchers, ends_at, reason, created_by)
               VALUES (%s, %s, %s, %s) RETURNING id""",
            (Json(matchers), ends_at, reason, actor),
        )
        return int(cur.fetchone()[0])


# ---- 维护：数据生命周期（TTL）----
def stale_resolve(hours: int = 24, source: str | None = None, force: bool = False,
                  dry: bool = True, kinds: list[str] | None = None) -> dict:
    """把长时间没有任何动静的 firing 告警判为过期（维护任务用）。

    为什么默认不关：自动关掉一条还没解决的真实告警，比留着几条测试数据危险得多。
    所以要么指定 source，要么 force=1，二选一才动手。

    「没有动静」= updated_at 早于 hours 之前。仍在重复上报的告警 updated_at 会刷新，
    不会被误判。

    `kinds` 是**安全阀**：定时任务只判死机器产生的告警（job_failure / probe），
    人工与 webhook 进来的一律不碰——那些可能是「上游不再重发」，不代表问题解决了。
    """
    hours = max(1, min(int(hours), 24 * 90))
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        where = ["status = 'firing'", "COALESCE(last_seen_at, updated_at) < now() - (%s || ' hours')::interval"]
        args: list = [hours]
        if source:
            where.append("source_id IN (SELECT id FROM alert_source WHERE name = %s)")
            args.append(source)
        if kinds:
            where.append("signal_kind = ANY(%s)")
            args.append(list(kinds))
        sql = f"SELECT id, dedupe_key, source_id, entity_id, severity FROM alerts WHERE {' AND '.join(where)}"
        cur.execute(sql, args)
        rows = [dict(r) for r in cur.fetchall()]
        if dry or not rows:
            return {"dry": dry, "matched": len(rows), "resolved": 0,
                    "ids": [r["id"] for r in rows[:20]], "hours": hours,
                    "guard": "source" if source else ("force" if force else "none")}
        if not source and not force:
            return {"dry": False, "matched": len(rows), "resolved": 0, "ids": [],
                    "hours": hours, "guard": "none",
                    "error": "拒绝执行：需要指定 source 或 force=1（避免误关真实告警）"}
        ids = [r["id"] for r in rows]
        cur.execute(
            """UPDATE alerts SET status='resolved', ends_at=now(), updated_at=now()
               WHERE id = ANY(%s)""", (ids,))
        resolved = cur.rowcount
        for r in rows:
            cur.execute(
                """INSERT INTO alert_events (alert_id, kind, actor, payload)
                   VALUES (%s, 'auto_expired', 'maintenance', %s::jsonb)""",
                (r["id"], Json(
                    {"reason": "stale_silent", "hours": hours,
                     "source_filter": source or "", "force": bool(force)})),
            )
    # 判死之后事件要跟着收：这些告警可能挂着未关闭的事件，不走 detach 就会留下空事件
    from . import incident as incident_mod

    inc = incident_mod.reconcile()
    return {"dry": False, "matched": len(rows), "resolved": resolved,
            "ids": ids[:20], "hours": hours, "kinds": kinds or [],
            "guard": "source" if source else "force", "incidents": inc}


def prune(days: int = 30) -> dict:
    """清理过期数据。保留未恢复告警与 24h 内的所有记录。

    取舍：已恢复的告警按天清理，未恢复的永不自动删（那是「还没处理的问题」）。
    """
    days = max(1, int(days))
    with conn() as c, c.cursor() as cur:
        cur.execute(
            """DELETE FROM alerts
               WHERE status='resolved'
                 AND COALESCE(ends_at, updated_at) < now() - (%s || ' days')::interval""",
            (days,),
        )
        alerts = cur.rowcount
        cur.execute("DELETE FROM alert_events WHERE at < now() - (%s || ' days')::interval", (days,))
        events = cur.rowcount
        cur.execute("DELETE FROM alert_notifications WHERE created_at < now() - (%s || ' days')::interval", (days,))
        notes = cur.rowcount
        cur.execute("DELETE FROM probe_runs WHERE started_at < now() - (%s || ' days')::interval", (days,))
        runs = cur.rowcount
    # TTL 删掉已恢复的告警 = 事件成员被抽走：不对账就会留下 0 成员的僵尸事件
    from . import incident as incident_mod

    inc = incident_mod.reconcile()
    return {"alerts": alerts, "events": events, "notifications": notes,
            "probe_runs": runs, "days": days, "incidents": inc}


def noise_top(hours: int = 24, limit: int = 10) -> list[dict]:
    """噪声排名：谁在反复报。判断标准不是「报得多」，而是「翻转多 / 重复多」。"""
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """SELECT service, name, severity,
                      count(*)              AS occurrences,
                      sum(repeat_count)     AS total_signals,
                      sum(flip_count)       AS total_flips,
                      bool_or(flapping)     AS ever_flapping
               FROM alerts
               WHERE last_seen_at > now() - (%s || ' hours')::interval
               GROUP BY service, name, severity
               ORDER BY sum(flip_count) DESC, sum(repeat_count) DESC
               LIMIT %s""",
            (max(1, int(hours)), max(1, min(limit, 50))),
        )
        return [dict(r) for r in cur.fetchall()]


# ---- 父告警抑制子告警 ----
def firing_parents() -> list[dict]:
    """库里正在 firing 的父级告警（host / node / cluster）。"""
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """SELECT id, name, severity, entity_kind, entity_id, status
               FROM alerts
               WHERE status='firing' AND entity_kind IN ('host','node','cluster')
               ORDER BY CASE severity WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 ELSE 2 END
               LIMIT 200"""
        )
        return [dict(r) for r in cur.fetchall()]


def set_suppressed(alert_id: int, parent_id: int) -> None:
    with conn() as c, c.cursor() as cur:
        cur.execute(
            "UPDATE alerts SET suppressed_by=%s, suppressed_at=now(), updated_at=now() WHERE id=%s",
            (parent_id, alert_id),
        )


def release_suppressed(parent_id: int) -> list[dict]:
    """父恢复后释放子告警，返回释放的行。"""
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """UPDATE alerts SET suppressed_by=NULL, suppressed_at=NULL, updated_at=now()
               WHERE suppressed_by=%s AND status='firing'
               RETURNING *""",
            (parent_id,),
        )
        return [dict(r) for r in cur.fetchall()]


def suppressed_count(parent_id: int) -> int:
    """父告警当前压住了多少条子告警（用于消息与页面）。"""
    with conn() as c, c.cursor() as cur:
        cur.execute("SELECT count(*) FROM alerts WHERE suppressed_by=%s AND status='firing'", (parent_id,))
        row = cur.fetchone()
        return int(row[0]) if row else 0


def firing_children_of(host_id: str) -> list[dict]:
    """标签里指向该 host 的、正在 firing 的告警（排除父自身）。"""
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """SELECT * FROM alerts
               WHERE status='firing' AND suppressed_by IS NULL
                 AND (labels->>'host' = %s OR labels->>'node' = %s OR labels->>'cluster' = %s)
                 AND NOT (entity_kind IN ('host','node','cluster') AND entity_id = %s)""",
            (host_id, host_id, host_id, host_id),
        )
        return [dict(r) for r in cur.fetchall()]


def set_topology(alert_id: int, snap: dict) -> None:
    """把影响面快照挂到告警上（告警不存拓扑，只存「当时算出来的结果」）。"""
    with conn() as c, c.cursor() as cur:
        cur.execute(
            "UPDATE alerts SET related_topology=%s::jsonb, updated_at=now() WHERE id=%s",
            (Json(snap), alert_id),
        )


# ---- 字段映射模板 ----
def list_mappings() -> list[dict]:
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT id, name, description, source_kind, mapping, enabled, updated_at FROM alert_source_mappings ORDER BY id")
        return [dict(r) for r in cur.fetchall()]


def get_mapping(name: str) -> dict | None:
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT * FROM alert_source_mappings WHERE name=%s", (name,))
        row = cur.fetchone()
        return dict(row) if row else None


def upsert_mapping(name: str, description: str, source_kind: str, mapping: dict, enabled: bool = True) -> dict:
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """INSERT INTO alert_source_mappings (name, description, source_kind, mapping, enabled)
               VALUES (%s, %s, %s, %s::jsonb, %s)
               ON CONFLICT (name) DO UPDATE
                  SET description=EXCLUDED.description, source_kind=EXCLUDED.source_kind,
                      mapping=EXCLUDED.mapping, enabled=EXCLUDED.enabled, updated_at=now()
               RETURNING *""",
            (name, description[:500], source_kind, Json(mapping), enabled),
        )
        return dict(cur.fetchone())


def delete_mapping(name: str) -> bool:
    with conn() as c, c.cursor() as cur:
        cur.execute("DELETE FROM alert_source_mappings WHERE name=%s", (name,))
        return cur.rowcount > 0


# ---- 通道 / 路由 / 值班表 ----
def list_channels() -> list[dict]:
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT id, name, kind, config, description, enabled, updated_at FROM alert_channels ORDER BY id")
        return [dict(r) for r in cur.fetchall()]


def channels_by_names(names: list[str]) -> list[dict]:
    if not names:
        return []
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            "SELECT id, name, kind, config, enabled FROM alert_channels WHERE name = ANY(%s) AND enabled",
            (names,),
        )
        rows = {r["name"]: dict(r) for r in cur.fetchall()}
    # 保持路由里写的顺序（先配的先用）
    return [rows[n] for n in names if n in rows]


def upsert_channel(name: str, kind: str, config: dict, description: str = "", enabled: bool = True) -> dict:
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """INSERT INTO alert_channels (name, kind, config, description, enabled)
               VALUES (%s, %s, %s::jsonb, %s, %s)
               ON CONFLICT (name) DO UPDATE
                  SET kind=EXCLUDED.kind, config=EXCLUDED.config, description=EXCLUDED.description,
                      enabled=EXCLUDED.enabled, updated_at=now()
               RETURNING *""",
            (name, kind, Json(config), description[:500], enabled),
        )
        return dict(cur.fetchone())


def delete_channel(name: str) -> bool:
    with conn() as c, c.cursor() as cur:
        cur.execute("DELETE FROM alert_channels WHERE name=%s", (name,))
        return cur.rowcount > 0


def list_routes() -> list[dict]:
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""SELECT id, name, priority, matcher, channel_names, enabled, updated_at
                       FROM alert_routes ORDER BY priority ASC, id ASC""")
        return [dict(r) for r in cur.fetchall()]


def upsert_route(name: str, priority: int, matcher: dict, channel_names: list[str], enabled: bool = True) -> dict:
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """INSERT INTO alert_routes (name, priority, matcher, channel_names, enabled)
               VALUES (%s, %s, %s::jsonb, %s::jsonb, %s)
               ON CONFLICT (name) DO UPDATE
                  SET priority=EXCLUDED.priority, matcher=EXCLUDED.matcher,
                      channel_names=EXCLUDED.channel_names, enabled=EXCLUDED.enabled, updated_at=now()
               RETURNING *""",
            (name, int(priority), Json(matcher), Json(channel_names), enabled),
        )
        return dict(cur.fetchone())


def delete_route(name: str) -> bool:
    with conn() as c, c.cursor() as cur:
        cur.execute("DELETE FROM alert_routes WHERE name=%s", (name,))
        return cur.rowcount > 0


def list_rotations() -> list[dict]:
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""SELECT id, name, members, timezone, start_date, enabled, updated_at,
                              period_hours, handoff_time, period_unit, period_count, workdays_only
                       FROM oncall_rotations WHERE enabled ORDER BY id""")
        return [dict(r) for r in cur.fetchall()]


def upsert_rotation(name: str, members: list[str], timezone: str = "Asia/Shanghai",
                    start_date: str | None = None, enabled: bool = True,
                    period_hours: int = 24, handoff_time: str = "09:00",
                    period_unit: str | None = None, period_count: int | None = None,
                    workdays_only: bool = False) -> dict:
    if not period_unit:
        unit, cnt = routing.period_of({"period_hours": period_hours})
    else:
        unit, cnt = period_unit, max(1, int(period_count or 1))
    hours = routing._UNIT_HOURS.get(unit, 720) * cnt
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """INSERT INTO oncall_rotations (name, members, timezone, start_date, enabled,
                                            period_hours, handoff_time, period_unit, period_count,
                                            workdays_only, updated_at)
               VALUES (%s,%s::jsonb,%s,COALESCE(%s::date, CURRENT_DATE),%s,%s,%s,%s,%s,%s,now())
               ON CONFLICT (name) DO UPDATE SET
                 members=EXCLUDED.members, timezone=EXCLUDED.timezone,
                 start_date=COALESCE(%s::date, oncall_rotations.start_date),
                 enabled=EXCLUDED.enabled, period_hours=EXCLUDED.period_hours,
                 handoff_time=EXCLUDED.handoff_time, period_unit=EXCLUDED.period_unit,
                 period_count=EXCLUDED.period_count, updated_at=now()
               RETURNING id, name, members, timezone, start_date, enabled, updated_at,
                         period_hours, handoff_time, period_unit, period_count, workdays_only""",
            (name, json.dumps(members), timezone, start_date, enabled, hours, handoff_time,
             unit, cnt, bool(workdays_only), start_date),
        )
        return cur.fetchone()


def delete_rotation(name: str) -> bool:
    with conn() as c, c.cursor() as cur:
        cur.execute("DELETE FROM oncall_rotations WHERE name=%s", (name,))
        return cur.rowcount > 0


# ---- 临时换班 ----
def list_overrides(rotation_name: str | None = None, active_only: bool = False) -> list[dict]:
    q = "SELECT id, rotation_name, member, start_at, end_at, reason, created_at FROM oncall_overrides"
    cond, args = [], []
    if rotation_name:
        cond.append("rotation_name=%s"); args.append(rotation_name)
    if active_only:
        cond.append("now() BETWEEN start_at AND end_at")
    if cond:
        q += " WHERE " + " AND ".join(cond)
    q += " ORDER BY start_at DESC LIMIT 200"
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(q, tuple(args))
        return [dict(r) for r in cur.fetchall()]


def add_override(rotation_name: str, member: str, start_at, end_at, reason: str = "",
                 allow_conflict: bool = False) -> dict:
    """新增换班。默认先查冲突：同一时段已经有人顶班，直接报错而不是让两条记录打架。

    冲突是运维里最容易被忽视的那类错——两条换班记录并存时，「现在谁值班」取决于
    查询顺序，谁都不觉得自己配错了。所以这里宁可拒绝写入。
    """
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        if not allow_conflict:
            cur.execute(
                """SELECT id, member, start_at, end_at, reason FROM oncall_overrides
                   WHERE rotation_name=%s AND start_at < %s AND end_at > %s
                   ORDER BY start_at LIMIT 1""",
                (rotation_name, end_at, start_at),
            )
            hit = cur.fetchone()
            if hit:
                raise ValueError(
                    f"该时段已有换班：{hit['member']} "
                    f"{hit['start_at']:%m-%d %H:%M} → {hit['end_at']:%m-%d %H:%M}"
                    + (f"（{hit['reason']}）" if hit.get("reason") else "")
                )
        cur.execute(
            """INSERT INTO oncall_overrides (rotation_name, member, start_at, end_at, reason)
               VALUES (%s,%s,%s,%s,%s)
               RETURNING id, rotation_name, member, start_at, end_at, reason""",
            (rotation_name, member, start_at, end_at, reason),
        )
        return cur.fetchone()


def noise_silence_draft(service: str, name: str, hours: int = 24, scope: str = "alert") -> dict:
    """给噪声 Top 里的一条生成静默草案，并**当场统计会命中多少条**。

    翻译逻辑在 app/noise.py（纯函数、有单测），这里只负责取真实 labels 并把命中数数出来。
    """
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """SELECT id, labels, status FROM alerts
               WHERE last_seen_at > now() - (%s || ' hours')::interval
                 AND (%s = '' OR service = %s)""",
            (max(1, int(hours)), service or "", service or ""),
        )
        rows = [dict(r) for r in cur.fetchall()]
        label_rows = [(r.get("labels") or {}) for r in rows]
        open_ids = [int(r["id"]) for r in rows if str(r.get("status")) == "firing"][:200]

    if not label_rows:
        return {"matchers": [], "matched": 0, "bucket": 0, "open_ids": [], "note": "窗口内没有告警"}

    keys: set[str] = set()
    for labels in label_rows:
        keys.update(str(k) for k in labels.keys())

    matchers = noise.build_matchers(keys, service, name, scope)
    if not matchers:
        return {"matchers": [], "matched": 0, "bucket": len(label_rows), "open_ids": open_ids,
                "note": "这些告警没有 alertname/service 标签，无法按规则静默；只能批量静默当前还开着的告警（新告警仍会进来）"}

    matched = noise.count_matching(matchers, label_rows)
    return {
        "matchers": matchers,
        "matched": matched,
        "bucket": len(label_rows),
        "open_ids": open_ids,
        "note": "" if matched else "这套 matcher 在窗口内命中 0 条：labels 结构和预期不符，别直接发",
    }


def delete_override(override_id: int) -> bool:
    with conn() as c, c.cursor() as cur:
        cur.execute("DELETE FROM oncall_overrides WHERE id=%s", (override_id,))
        return cur.rowcount > 0


def delete_overrides_between(rotation_name: str, start_at, end_at) -> int:
    """清掉与新时段重叠的换班记录（日历上改班时先清后写，避免两条打架）。"""
    with conn() as c, c.cursor() as cur:
        cur.execute(
            """DELETE FROM oncall_overrides
               WHERE rotation_name=%s AND start_at < %s AND end_at > %s""",
            (rotation_name, end_at, start_at),
        )
        return cur.rowcount


def channel_health(hours: int = 24) -> list[dict]:
    """每个通道的推送健康度（默认近 24 小时）。

    只统计 sent / failed；skipped（静默、抖动抑制、冷却）不算失败——
    那是策略生效，不是通道坏了。这一点必须分开，否则「降噪做得好」会被看成「通道不健康」。
    """
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """SELECT channel,
                      count(*)                                          AS total,
                      count(*) FILTER (WHERE status = 'sent')           AS sent,
                      count(*) FILTER (WHERE status = 'failed')         AS failed,
                      count(*) FILTER (WHERE status = 'skipped')        AS skipped,
                      max(created_at)                                   AS last_at,
                      max(created_at) FILTER (WHERE status = 'failed')  AS last_failed_at,
                      (array_agg(error ORDER BY created_at DESC)
                         FILTER (WHERE status = 'failed' AND error <> ''))[1] AS last_error
                 FROM alert_notifications
                WHERE created_at > now() - (%s || ' hours')::interval
                GROUP BY channel
                ORDER BY failed DESC, total DESC""",
            (hours,),
        )
        rows = [dict(r) for r in cur.fetchall()]
    for r in rows:
        attempted = (r["sent"] or 0) + (r["failed"] or 0)
        r["success_rate"] = round((r["sent"] or 0) / attempted, 3) if attempted else None
        r["attempted"] = attempted
    return rows


def metrics_series(hours: int = 24) -> list[dict]:
    """按小时分桶的告警趋势：新触发 / 已恢复。

    首页那张「最近到底忙不忙」的图靠它——只给总数看不出趋势，看不出半夜三点那波。
    """
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """WITH buckets AS (
                   SELECT generate_series(
                            date_trunc('hour', now()) - ((%s - 1) || ' hours')::interval,
                            date_trunc('hour', now()),
                            interval '1 hour') AS ts
               )
               SELECT to_char(b.ts, 'MM-DD HH24:00')                        AS label,
                      b.ts                                                    AS ts,
                      (SELECT count(*) FROM alerts a
                        WHERE a.starts_at >= b.ts AND a.starts_at < b.ts + interval '1 hour') AS fired,
                      (SELECT count(*) FROM alerts a
                        WHERE a.ends_at >= b.ts AND a.ends_at < b.ts + interval '1 hour')     AS resolved
                 FROM buckets b
                ORDER BY b.ts""",
            (hours,),
        )
        return [dict(r) for r in cur.fetchall()]


def ack_bulk(ids: list[int], actor: str) -> dict:
    """批量确认。一条 SQL 处理完，返回真正被改到的主键。

    为什么要有批量：一次故障常常连带几十条从属告警，逐条点确认的结果是**没人点**——
    MTTA 长期为 0 就是这件事的直接后果。
    """
    if not ids:
        return {"updated": [], "missing": []}
    now = datetime.now(timezone.utc)
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """UPDATE alerts SET ack_at=%s, ack_by=%s, updated_at=%s
               WHERE id = ANY(%s) RETURNING id""",
            (now, actor[:64], now, ids),
        )
        updated = [r["id"] for r in cur.fetchall()]
    for aid in updated:
        add_event(aid, "acked", actor, {"batch": True})
    missing = [i for i in ids if i not in set(updated)]
    return {"updated": updated, "missing": missing}


def silence_bulk(ids: list[int], until: datetime, actor: str, reason: str = "") -> dict:
    """批量静默。静默是「暂时不推」，不是「标记已处理」——所以 ack 与 silence 是两个动作。"""
    if not ids:
        return {"updated": [], "missing": []}
    now = datetime.now(timezone.utc)
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """UPDATE alerts SET silenced_until=%s, updated_at=%s
               WHERE id = ANY(%s) RETURNING id""",
            (until, now, ids),
        )
        updated = [r["id"] for r in cur.fetchall()]
    for aid in updated:
        add_event(aid, "silenced", actor,
                  {"until": until.isoformat(), "reason": reason, "batch": True})
    missing = [i for i in ids if i not in set(updated)]
    return {"updated": updated, "missing": missing}


# ---- 联系人绑定（值班人 → 通道外部 ID） ----
def list_contacts() -> list[dict]:
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """SELECT id, name, channel, external_id, note, enabled, updated_at
                 FROM contact_bindings ORDER BY name, channel"""
        )
        return [dict(r) for r in cur.fetchall()]


def upsert_contact(name: str, channel: str, external_id: str, note: str = "",
                   enabled: bool = True) -> dict:
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """INSERT INTO contact_bindings (name, channel, external_id, note, enabled, updated_at)
               VALUES (%s,%s,%s,%s,%s,now())
               ON CONFLICT (name, channel) DO UPDATE SET
                 external_id=EXCLUDED.external_id, note=EXCLUDED.note,
                 enabled=EXCLUDED.enabled, updated_at=now()
               RETURNING id, name, channel, external_id, note, enabled, updated_at""",
            (name, channel, external_id, note, enabled),
        )
        return cur.fetchone()


def delete_contact(name: str, channel: str) -> bool:
    with conn() as c, c.cursor() as cur:
        cur.execute("DELETE FROM contact_bindings WHERE name=%s AND channel=%s", (name, channel))
        return cur.rowcount > 0


def contact_lookup(name: str, channel: str) -> str:
    """查一个人在某通道的 external_id；查不到返回空串（不猜）。"""
    if not name:
        return ""
    with conn() as c, c.cursor() as cur:
        cur.execute(
            "SELECT external_id FROM contact_bindings WHERE name=%s AND channel=%s AND enabled LIMIT 1",
            (name, channel),
        )
        row = cur.fetchone()
        return str(row[0]) if row else ""


# ---- 节假日 / 调休 ----
def list_holidays(from_date: str | None = None, to_date: str | None = None) -> list[dict]:
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """SELECT to_char(day, 'YYYY-MM-DD') AS day, name, kind, note
                 FROM oncall_holidays
                WHERE (%s::date IS NULL OR day >= %s::date)
                  AND (%s::date IS NULL OR day <= %s::date)
                ORDER BY day""",
            (from_date, from_date, to_date, to_date),
        )
        return [dict(r) for r in cur.fetchall()]


def holiday_map(from_date: str | None = None, to_date: str | None = None) -> dict[str, str]:
    """{日期: kind} —— 值班计算只要这个形状。"""
    return {r["day"]: r["kind"] for r in list_holidays(from_date, to_date)}


def upsert_holiday(day: str, name: str = "", kind: str = "holiday", note: str = "") -> dict:
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """INSERT INTO oncall_holidays (day, name, kind, note) VALUES (%s::date,%s,%s,%s)
               ON CONFLICT (day) DO UPDATE SET name=EXCLUDED.name, kind=EXCLUDED.kind, note=EXCLUDED.note
               RETURNING to_char(day,'YYYY-MM-DD') AS day, name, kind, note""",
            (day, name, kind, note),
        )
        return cur.fetchone()


def delete_holiday(day: str) -> bool:
    with conn() as c, c.cursor() as cur:
        cur.execute("DELETE FROM oncall_holidays WHERE day=%s::date", (day,))
        return cur.rowcount > 0
