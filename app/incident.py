"""事件聚合（L4）：把「一次故障」从「一堆告警」里拣出来。

为什么值得做：真正出事的时候，一次数据库故障会带出 20 条告警（复制延迟、连接数满、
慢查询、上游 5xx）。值班的人要自己把这 20 条在脑子里拼成一件事，而这件事本身就是
最耗时的部分。事件层让「现在有几件事、分别多严重」变成一眼能看的东西。

规则（写死，刻意不做可配置 DSL）：
  * 聚合键 = service | environment。命名不规范时聚不到一起，但至少不会聚错。
  * 30 分钟窗口：同键的新告警归入最后一个还开着的事件；超过窗口就开新事件。
  * 事件级别取成员最高；成员全 resolved → 事件自动关闭。
  * 事件只**追加**告警，不移动：一条告警归属哪个事件，事后不该被改写。
"""
from __future__ import annotations

import logging

from psycopg2.extras import Json, RealDictCursor

from .db import conn

log = logging.getLogger("zebraalert.incident")

WINDOW_MINUTES = 30
_SEV_ORDER = {"P0": 0, "P1": 1, "P2": 2}


def _worse(a: str, b: str) -> str:
    return a if _SEV_ORDER.get(a, 9) <= _SEV_ORDER.get(b, 9) else b


def _key(alert: dict) -> str:
    service = (alert.get("service") or "").strip().lower()
    env = (alert.get("environment") or "").strip().lower()
    if not service:
        # 没服务名的告警不聚合：聚成一坨「其他」反而藏起问题
        return ""
    return f"{service}|{env}"


def attach(alert_row: dict) -> int | None:
    """把一条 firing 告警挂到事件上（必要时新建）。返回 incident_id。"""
    key = _key(alert_row)
    if not key:
        return None
    sev = str(alert_row.get("severity") or "P2")
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """SELECT * FROM alert_incidents
               WHERE incident_key = %s AND status = 'open'
                 AND last_seen_at > now() - (%s || ' minutes')::interval
               ORDER BY last_seen_at DESC LIMIT 1
               FOR UPDATE""",
            (key, WINDOW_MINUTES),
        )
        row = cur.fetchone()
        if row is None:
            title = f"{alert_row.get('service') or '未命名'} 相关告警"
            cur.execute(
                """INSERT INTO alert_incidents
                     (incident_key, title, service, environment, severity, alert_count, open_count,
                      first_seen_at, last_seen_at)
                   VALUES (%s, %s, %s, %s, %s, 1, 1, now(), now())
                   RETURNING id""",
                (key, title[:120], str(alert_row.get("service") or "")[:80],
                 str(alert_row.get("environment") or "")[:40], sev),
            )
            inc_id = int(cur.fetchone()["id"])
        else:
            inc_id = int(row["id"])
            cur.execute(
                """UPDATE alert_incidents
                   SET alert_count = alert_count + 1, open_count = open_count + 1,
                       severity = %s, last_seen_at = now(), updated_at = now()
                   WHERE id = %s""",
                (_worse(sev, str(row["severity"])), inc_id),
            )
        cur.execute("UPDATE alerts SET incident_id = %s WHERE id = %s",
                    (inc_id, int(alert_row["id"])))
    return inc_id


def detach_on_resolve(alert_row: dict) -> int | None:
    """告警恢复：事件里未恢复数 -1；归零则关闭事件。"""
    inc_id = alert_row.get("incident_id")
    if not inc_id:
        return None
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """UPDATE alert_incidents
               SET open_count = GREATEST(open_count - 1, 0), last_seen_at = now(), updated_at = now()
               WHERE id = %s RETURNING open_count, status""",
            (int(inc_id),),
        )
        row = cur.fetchone()
        if row and int(row["open_count"]) == 0 and row["status"] == "open":
            cur.execute(
                """UPDATE alert_incidents
                   SET status='closed', closed_at=now(), closed_by='auto', updated_at=now()
                   WHERE id=%s""",
                (int(inc_id),),
            )
    return int(inc_id)


def list_incidents(status: str = "open", limit: int = 50) -> list[dict]:
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        if status == "open":
            cur.execute("SELECT * FROM v_open_incidents LIMIT %s", (limit,))
            rows = [dict(r) for r in cur.fetchall()]
            for r in rows:
                r["alerts"] = r.get("alerts") or []
            return rows
        cur.execute(
            """SELECT * FROM alert_incidents WHERE status = %s
               ORDER BY last_seen_at DESC LIMIT %s""",
            (status, limit),
        )
        return [dict(r) for r in cur.fetchall()]


def close(incident_id: int, actor: str) -> dict | None:
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """UPDATE alert_incidents
               SET status='closed', closed_at=now(), closed_by=%s, updated_at=now()
               WHERE id=%s AND status='open' RETURNING *""",
            (actor[:64], incident_id),
        )
        row = cur.fetchone()
        return dict(row) if row else None


def backfill(limit: int = 500) -> dict:
    """把还在 firing 的老告警补进事件（新功能上线时用一次）。"""
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """SELECT id, name, service, environment, severity, status FROM alerts
               WHERE status='firing' AND incident_id IS NULL
               ORDER BY id LIMIT %s""",
            (limit,),
        )
        rows = [dict(r) for r in cur.fetchall()]
    made = 0
    for r in rows:
        if attach(r):
            made += 1
    return {"scanned": len(rows), "attached": made}
