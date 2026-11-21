"""告警 → 处置编排（playbook）。

边界：这里只做「这条告警该跑哪个预案」，然后调 ZebraJob 启动任务。
审批、执行、验证、回滚都在 ZebraJob 里，ZebraAlert 不碰。

三条约束：
1. **冷却**：同一条告警持续重发（firing → repeated）不能再触发第二次，
   否则一次故障会把预案跑成风暴。
2. **只在「新触发」时点火**：repeated 不触发，reopened 触发。
3. **触发失败不影响告警入库**：告警是主线，预案是增强。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import httpx
import psycopg2.extras

from .config import settings
from .db import conn

log = logging.getLogger("zebraalert.playbooks")


def list_playbooks() -> list[dict]:
    with conn() as c, c.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT * FROM v_playbook_activity ORDER BY id")
        return [dict(r) for r in cur.fetchall()]


def create_playbook(body: dict) -> dict:
    with conn() as c, c.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """INSERT INTO alert_playbooks (name, match, job_name, cooldown_minutes, enabled)
               VALUES (%s, %s::jsonb, %s, %s, %s) RETURNING *""",
            (body["name"], __import__("json").dumps(body.get("match") or {}),
             body["job_name"], body.get("cooldown_minutes", 30), body.get("enabled", True)),
        )
        return dict(cur.fetchone())


def delete_playbook(playbook_id: int) -> bool:
    with conn() as c, c.cursor() as cur:
        cur.execute("DELETE FROM alert_playbooks WHERE id=%s", (playbook_id,))
        return cur.rowcount > 0


def recent_runs(limit: int = 50) -> list[dict]:
    with conn() as c, c.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """SELECT r.*, p.name AS playbook_name FROM alert_playbook_runs r
               JOIN alert_playbooks p ON p.id = r.playbook_id
               ORDER BY r.at DESC LIMIT %s""",
            (max(1, min(limit, 500)),),
        )
        return [dict(r) for r in cur.fetchall()]


def _matches(rule: dict, alert: dict) -> bool:
    """规则命中：所有给出的字段都要满足（AND）。空规则不命中任何告警。"""
    if not rule:
        return False
    sev = rule.get("severity")
    if sev:
        wanted = sev if isinstance(sev, list) else [sev]
        if alert.get("severity") not in wanted:
            return False
    if rule.get("service") and rule["service"] != alert.get("service"):
        return False
    if rule.get("signal_kind") and rule["signal_kind"] != alert.get("signal_kind"):
        return False
    if rule.get("name_contains") and rule["name_contains"].lower() not in (alert.get("name") or "").lower():
        return False
    if rule.get("environment") and rule["environment"] != alert.get("environment"):
        return False
    return True


def _record(playbook_id: int, alert_id: int, job_name: str, status: str, error: str = "", payload: dict | None = None) -> None:
    import json

    with conn() as c, c.cursor() as cur:
        cur.execute(
            """INSERT INTO alert_playbook_runs (playbook_id, alert_id, job_name, status, error, payload)
               VALUES (%s, %s, %s, %s, %s, %s::jsonb)""",
            (playbook_id, alert_id, job_name, status, error[:500], json.dumps(payload or {}, ensure_ascii=False)),
        )


def trigger_for(row: dict, action: str) -> list[dict]:
    """新触发/重开的告警 → 找匹配的 playbook → 调 ZebraJob 启动任务。

    返回每个命中的 playbook 的处理结果（便于在 ingest 响应里回显）。
    """
    if action not in ("ingested", "reopened"):
        return []
    if not settings.job_url:
        return []

    with conn() as c, c.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT * FROM alert_playbooks WHERE enabled ORDER BY id")
        books = [dict(r) for r in cur.fetchall()]

    out: list[dict] = []
    now = datetime.now(timezone.utc)
    for book in books:
        if not _matches(book.get("match") or {}, row):
            continue
        # 冷却：同一 playbook 在冷却窗口内只点火一次
        last = book.get("last_fired_at")
        if last and now - last < timedelta(minutes=int(book["cooldown_minutes"])):
            _record(book["id"], int(row["id"]), book["job_name"], "skipped_cooldown",
                    f"冷却中（{book['cooldown_minutes']} 分钟内已触发过）")
            out.append({"playbook": book["name"], "status": "skipped_cooldown"})
            continue
        payload = {
            "alert_id": int(row["id"]),
            "alert_name": row.get("name"),
            "severity": row.get("severity"),
            "service": row.get("service"),
            "entity": f"{row.get('entity_kind')}:{row.get('entity_id')}",
            "entity_kind": row.get("entity_kind") or "",
            "entity_id": row.get("entity_id") or "",
            "environment": row.get("environment") or "",
            "signal_kind": row.get("signal_kind") or "",
            "summary": row.get("summary"),
        }
        try:
            with httpx.Client(timeout=8) as c:
                r = c.post(f"{settings.job_url}/job/api/jobs/by-name/{book['job_name']}/run", json=payload)
            ok = r.status_code < 300
            _record(book["id"], int(row["id"]), book["job_name"], "triggered" if ok else "failed",
                    "" if ok else f"HTTP {r.status_code}: {r.text[:200]}", payload)
            if ok:
                with conn() as c2, c2.cursor() as cur2:
                    cur2.execute("UPDATE alert_playbooks SET last_fired_at=now(), updated_at=now() WHERE id=%s",
                                 (book["id"],))
            out.append({"playbook": book["name"], "status": "triggered" if ok else "failed",
                        "response": r.text[:200]})
        except Exception as exc:  # noqa: BLE001 —— 预案失败不能影响告警入库
            log.warning("触发 playbook %s 失败: %s", book["name"], exc)
            _record(book["id"], int(row["id"]), book["job_name"], "failed", str(exc), payload)
            out.append({"playbook": book["name"], "status": "failed", "error": str(exc)[:200]})
    return out
