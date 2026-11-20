"""ZebraAlert API。

路由前缀 /alert/api（网关按此前缀转发），端口 4127。
所有写路径都不做「猜」：归一化 → 去重 → 关联 → 静默判定 → 推送，每一步都落 alert_events。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import correlate, db, escalate, normalize, notify, silence, store
from .config import settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("zebraalert")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.autoinit:
        db.init_schema()
    escalate.start()
    yield
    escalate.stop()


app = FastAPI(title="ZebraAlert", version="0.1.0", lifespan=lifespan)


def require_token(x_alert_token: str | None = Header(default=None)) -> None:
    if not settings.ingest_token:
        return
    if x_alert_token != settings.ingest_token:
        raise HTTPException(status_code=401, detail="invalid alert token")


# ---------------- 健康 ----------------
@app.get("/health")
@app.get("/alert/health")
def health() -> dict:
    ok = True
    try:
        db.ping()
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(status_code=503, content={"status": "degraded", "db": str(exc)})
    return {"status": "ok" if ok else "degraded", "db": True, "service": "zebraalert"}


# ---------------- 接入 ----------------
def _ingest(kind: str, payload: dict, source_name: str | None = None) -> dict:
    if kind not in normalize.NORMALIZERS:
        raise HTTPException(status_code=400, detail=f"unsupported source kind: {kind}")
    alerts = normalize.NORMALIZERS[kind](payload)
    if not alerts:
        return {"received": 0, "results": []}

    source_id = store.ensure_source(source_name or kind, kind)
    all_silences = store.active_silences()
    results = []

    for a in alerts:
        row, action = store.upsert_alert(source_id, a)

        # D2：新触发的告警才做关联（恢复/重复不再查库）
        if action == "ingested" and row["status"] == "firing":
            changes = correlate.find_recent_changes(row.get("service") or "", row.get("environment") or "")
            if changes:
                store.set_related_changes(int(row["id"]), changes)
                row["related_changes"] = changes

        # 静默：matcher 命中则不推（告警本身仍入库）
        hit = silence.silenced_by(all_silences, row.get("labels") or {})
        if hit:
            until = hit["ends_at"]
            store.set_silenced(int(row["id"]), until, "silence:" + str(hit["id"]), hit.get("reason") or "")
            row["silenced_until"] = until

        push = []
        if action in ("ingested", "reopened"):
            ok, why = notify.should_notify(row, "firing")
            if ok:
                push = notify.deliver(row, "firing")
            else:
                store.record_notification(int(row["id"]), "route", row["severity"], "skipped", why, {})
        elif action == "resolved":
            ok, why = notify.should_notify(row, "resolved")
            if ok:
                push = notify.deliver(row, "resolved")

        results.append(
            {
                "id": int(row["id"]),
                "action": action,
                "severity": row["severity"],
                "service": row.get("service"),
                "silenced": bool(row.get("silenced_until")),
                "related_changes": len(row.get("related_changes") or []),
                "push": push,
            }
        )

    return {"received": len(alerts), "results": results}


@app.post("/alert/api/ingest/{kind}", dependencies=[Depends(require_token)])
def ingest(kind: str, payload: dict[str, Any], source: str | None = Query(default=None)) -> dict:
    return _ingest(kind, payload, source)


# ---------------- 查询 ----------------
@app.get("/alert/api/alerts")
def list_alerts(
    status: str | None = Query(default=None, pattern="^(firing|resolved)$"),
    severity: str | None = Query(default=None, pattern="^(P0|P1|P2)$"),
    service: str | None = None,
    limit: int = 100,
) -> dict:
    return {"items": store.list_alerts(status, severity, service, limit)}


@app.get("/alert/api/alerts/{alert_id}")
def get_alert(alert_id: int) -> dict:
    row = store.get_alert(alert_id)
    if not row:
        raise HTTPException(status_code=404, detail="alert not found")
    with db.conn() as c, c.cursor() as cur:
        cur.execute(
            "SELECT kind, actor, at FROM alert_events WHERE alert_id=%s ORDER BY at DESC LIMIT 20", (alert_id,)
        )
        events = [{"kind": k, "actor": a, "at": str(t)} for k, a, t in cur.fetchall()]
        cur.execute(
            "SELECT channel, status, error, created_at FROM alert_notifications WHERE alert_id=%s ORDER BY id DESC LIMIT 10",
            (alert_id,),
        )
        notes = [{"channel": c_, "status": s, "error": e, "at": str(t)} for c_, s, e, t in cur.fetchall()]
    row["events"] = events
    row["notifications"] = notes
    return row


class AckBody(BaseModel):
    actor: str = Field(default="ops", max_length=64)


@app.post("/alert/api/alerts/{alert_id}/ack")
def ack(alert_id: int, body: AckBody) -> dict:
    row = store.ack(alert_id, body.actor)
    if not row:
        raise HTTPException(status_code=404, detail="alert not found")
    return {"ok": True, "id": alert_id, "ack_by": row["ack_by"]}


class SilenceBody(BaseModel):
    minutes: int = Field(default=60, ge=1, le=10080)
    reason: str = ""
    actor: str = "ops"


@app.post("/alert/api/alerts/{alert_id}/silence")
def silence_alert(alert_id: int, body: SilenceBody) -> dict:
    until = datetime.now(timezone.utc) + timedelta(minutes=body.minutes)
    row = store.set_silenced(alert_id, until, body.actor, body.reason)
    if not row:
        raise HTTPException(status_code=404, detail="alert not found")
    return {"ok": True, "id": alert_id, "silenced_until": until.isoformat()}


class Matcher(BaseModel):
    name: str
    value: str
    isRegex: bool = False


class GlobalSilenceBody(BaseModel):
    matchers: list[Matcher]
    minutes: int = Field(default=60, ge=1, le=10080)
    reason: str = ""
    actor: str = "ops"


@app.post("/alert/api/silences")
def create_silence(body: GlobalSilenceBody) -> dict:
    until = datetime.now(timezone.utc) + timedelta(minutes=body.minutes)
    sid = store.add_silence([m.model_dump() for m in body.matchers], until, body.reason, body.actor)
    return {"ok": True, "id": sid, "ends_at": until.isoformat()}


@app.get("/alert/api/stats")
def stats() -> dict:
    return store.stats()


@app.post("/alert/api/escalate/run")
def run_escalation(minutes: int | None = None) -> dict:
    return {"escalated": escalate.sweep_once(minutes)}
