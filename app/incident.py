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


def _recount(cur, incident_id: int) -> dict:
    """按成员的**真实状态**重算计数。

    为什么不用 `open_count = open_count + 1`：这条告警可能已经在事件里
    （重复上报、backfill、重新触发），增量会让计数一路漂到 16 而实际只有 5 条；
    而 TTL 删掉已恢复的成员时又没人减。计数只有从成员算才永远对得上。
    """
    cur.execute(
        """SELECT count(*) AS total, count(*) FILTER (WHERE status='firing') AS open
           FROM alerts WHERE incident_id = %s""",
        (incident_id,),
    )
    r = cur.fetchone() or {"total": 0, "open": 0}
    cur.execute(
        """UPDATE alert_incidents
           SET alert_count = %s, open_count = %s, updated_at = now()
           WHERE id = %s""",
        (int(r["total"]), int(r["open"]), incident_id),
    )
    return {"alert_count": int(r["total"]), "open_count": int(r["open"])}


def attach(alert_row: dict) -> int | None:
    """把一条 firing 告警挂到事件上（必要时新建）。返回 incident_id。"""
    key = _key(alert_row)
    if not key:
        return None
    sev = str(alert_row.get("severity") or "P2")
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        # 已经挂过就别重复计数（重复上报 / backfill 都会走到这里）
        cur.execute("SELECT incident_id FROM alerts WHERE id = %s", (int(alert_row["id"]),))
        cur_row = cur.fetchone()
        if cur_row and cur_row.get("incident_id"):
            return int(cur_row["incident_id"])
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
                   SET severity = %s, last_seen_at = now(), updated_at = now()
                   WHERE id = %s""",
                (_worse(sev, str(row["severity"])), inc_id),
            )
        cur.execute("UPDATE alerts SET incident_id = %s WHERE id = %s",
                    (inc_id, int(alert_row["id"])))
        _recount(cur, inc_id)
    return inc_id


def detach_on_resolve(alert_row: dict) -> int | None:
    """告警恢复：事件里未恢复数 -1；归零则关闭事件。"""
    inc_id = alert_row.get("incident_id")
    if not inc_id:
        return None
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        counts = _recount(cur, int(inc_id))
        cur.execute("SELECT status FROM alert_incidents WHERE id = %s", (int(inc_id),))
        row = dict(counts)
        row["status"] = (cur.fetchone() or {}).get("status")
        cur.execute("UPDATE alert_incidents SET last_seen_at = now() WHERE id = %s", (int(inc_id),))
        if row and int(row["open_count"]) == 0 and row["status"] == "open":
            cur.execute(
                """UPDATE alert_incidents
                   SET status='closed', closed_at=now(), closed_by='auto', updated_at=now()
                   WHERE id=%s""",
                (int(inc_id),),
            )
    return int(inc_id)


def reconcile() -> dict:
    """把事件表修回「和成员一致」的状态。

    三类脏数据都是真实产生过的：
      * 计数漂移（重复 attach / TTL 删掉已恢复成员，没人减）
      * 成员全恢复但事件还开着（resolve 没走 detach 的路径：stale / 批量 / prune）
      * 0 成员的孤儿事件（TTL 把恢复的成员删干净了）

    这个函数**可以随时重复跑**：先把计数按成员重算，再关掉没有 firing 成员的 open 事件。
    """
    with conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """UPDATE alert_incidents i
               SET alert_count = s.total, open_count = s.open, updated_at = now()
               FROM (
                   SELECT i2.id,
                          count(a.id) AS total,
                          count(a.id) FILTER (WHERE a.status = 'firing') AS open
                   FROM alert_incidents i2
                   LEFT JOIN alerts a ON a.incident_id = i2.id
                   GROUP BY i2.id
               ) s
               WHERE i.id = s.id
                 AND (i.alert_count <> s.total OR i.open_count <> s.open)"""
        )
        fixed = cur.rowcount
        cur.execute(
            """UPDATE alert_incidents i
               SET status='closed', closed_at=now(), closed_by='reconcile', updated_at=now()
               WHERE i.status='open'
                 AND NOT EXISTS (
                     SELECT 1 FROM alerts a WHERE a.incident_id = i.id AND a.status='firing'
                 )"""
        )
        closed = cur.rowcount
    if fixed or closed:
        log.warning("事件对账：修正计数 %s 条，关闭无未恢复成员的事件 %s 个", fixed, closed)
    return {"recounted": fixed, "closed": closed}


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
