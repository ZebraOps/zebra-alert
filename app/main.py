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

from . import db, escalate, incident, infer, mapping, normalize, notify, playbooks, probe, routing, signals, store
from .config import settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("zebraalert")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.autoinit:
        db.init_schema()
    if settings.internal_scheduler:
        escalate.start()
        probe.start()
    else:
        log.info("内置调度已关闭：探测与升级改由 ZebraJob 驱动")
    yield
    if settings.internal_scheduler:
        probe.stop()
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
    results = signals.process_alerts(source_name or kind, kind, alerts)
    return {"received": len(alerts), "results": results}


@app.post("/alert/api/ingest/{kind}", dependencies=[Depends(require_token)])
def ingest(kind: str, payload: dict[str, Any], source: str | None = Query(default=None)) -> dict:
    """kind: cloudevents | alertmanager | generic | zabbix

    - cloudevents：云事件总线（阿里云/腾讯云/AWS/Cloudflare）统一格式，按 CE id 幂等
    - alertmanager：Prometheus/vmalert/Grafana 兼容 webhook
    - zabbix：Zabbix media type
    - generic：自建脚本/人工注入，可显式指定 signal_kind 与 entity
    """
    return _ingest(kind, payload, source)


# ---------------- 事件聚合（L4） ----------------
@app.get("/alert/api/incidents")
def list_incidents(status: str = Query(default="open"), limit: int = Query(default=50, ge=1, le=200)) -> dict:
    items = incident.list_incidents(status, limit)
    return {"items": items, "count": len(items), "status": status}


@app.post("/alert/api/incidents/{incident_id}/close")
def close_incident(incident_id: int, x_user_name: str | None = Header(default=None)) -> dict:
    row = incident.close(incident_id, x_user_name or "manual")
    if not row:
        raise HTTPException(status_code=409, detail="事件不存在或已关闭")
    return row


@app.post("/alert/api/incidents/backfill")
def backfill_incidents(limit: int = Query(default=500, ge=1, le=5000)) -> dict:
    """把还在 firing 的老告警补进事件（上线时跑一次）。"""
    return incident.backfill(limit)


# ---------------- 主动探测（配置驱动） ----------------
class ProbeBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: str = Field(pattern="^(http|tcp|promql)$")
    config: dict[str, Any] = Field(default_factory=dict)
    interval_s: int = Field(default=60, ge=5, le=86400)
    timeout_s: int = Field(default=5, ge=1, le=120)
    severity: str = Field(default="P1", pattern="^(P0|P1|P2)$")
    consecutive_fail: int = Field(default=2, ge=1, le=20)
    consecutive_ok: int = Field(default=1, ge=1, le=20)
    entity_kind: str = "service"
    entity_id: str = ""
    environment: str = ""
    enabled: bool = True


@app.get("/alert/api/probes")
def list_probes() -> dict:
    return {"items": probe.list_targets()}


@app.post("/alert/api/probes", status_code=201)
def create_probe(body: ProbeBody) -> dict:
    try:
        return probe.create_target(body.model_dump())
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.patch("/alert/api/probes/{probe_id}")
def update_probe(probe_id: int, body: dict[str, Any]) -> dict:
    row = probe.update_target(probe_id, body)
    if not row:
        raise HTTPException(status_code=404, detail="probe not found")
    return row


@app.delete("/alert/api/probes/{probe_id}")
def delete_probe(probe_id: int) -> dict:
    if not probe.delete_target(probe_id):
        raise HTTPException(status_code=404, detail="probe not found")
    return {"ok": True, "id": probe_id}


@app.post("/alert/api/probes/{probe_id}/run")
def run_probe_now(probe_id: int) -> dict:
    target = probe.get_target(probe_id)
    if not target:
        raise HTTPException(status_code=404, detail="probe not found")
    return probe.run_target(target)


@app.get("/alert/api/probes/{probe_id}/runs")
def probe_runs(probe_id: int, limit: int = 20) -> dict:
    return {"items": probe.recent_runs(probe_id, limit)}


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
    # 这次告警触发过哪些处置预案（页面详情要用）
    with db.conn() as c, c.cursor() as cur:
        cur.execute(
            """SELECT p.name AS playbook, r.job_name, r.status, r.error, r.at
               FROM alert_playbook_runs r JOIN alert_playbooks p ON p.id = r.playbook_id
               WHERE r.alert_id = %s ORDER BY r.at DESC LIMIT 10""",
            (alert_id,),
        )
        pbruns = [{"playbook": a, "job_name": b, "status": c_, "error": d, "at": str(e)}
                  for a, b, c_, d, e in cur.fetchall()]
    row["events"] = events
    row["notifications"] = notes
    if row.get("suppressed_by"):
        parent = store.get_alert(int(row["suppressed_by"]))
        row["suppressed_by_name"] = (parent or {}).get("name")
    else:
        row["suppressed_children"] = store.suppressed_count(int(row["id"]))
    row["playbook_runs"] = pbruns
    return row


class AckBody(BaseModel):
    actor: str = Field(default="ops", max_length=64)


@app.post("/alert/api/alerts/{alert_id}/ack")
def ack(alert_id: int, body: AckBody) -> dict:
    row = store.ack(alert_id, body.actor)
    if not row:
        raise HTTPException(status_code=404, detail="alert not found")
    return {"ok": True, "id": alert_id, "ack_by": row["ack_by"]}


class BulkBody(BaseModel):
    ids: list[int] = Field(default_factory=list, max_length=200)
    actor: str = Field(default="ops", max_length=64)


@app.post("/alert/api/alerts/ack-batch")
def ack_batch(body: BulkBody) -> dict:
    """批量确认（单次最多 200 条）。

    上限是刻意的：一次「全选 + 确认」把 3000 条未读刷成已读，
    等于把告警系统关掉。真要处理上千条，应该先收敛规则，不是批量点确认。
    """
    if not body.ids:
        raise HTTPException(status_code=400, detail="ids 不能为空")
    if len(body.ids) > 200:
        raise HTTPException(status_code=400, detail="单次最多 200 条，请分批处理")
    return {"ok": True, **store.ack_bulk(body.ids, body.actor)}


class SilenceBody(BaseModel):
    minutes: int = Field(default=60, ge=1, le=10080)
    reason: str = ""
    actor: str = "ops"


@app.post("/alert/api/alerts/silence-batch")
def silence_batch(body: BulkBody, minutes: int = Query(default=60, ge=1, le=10080),
                  reason: str = Query(default="")) -> dict:
    """批量静默。静默只停止推送，不改告警状态——恢复通知仍会发。"""
    if not body.ids:
        raise HTTPException(status_code=400, detail="ids 不能为空")
    if len(body.ids) > 200:
        raise HTTPException(status_code=400, detail="单次最多 200 条，请分批处理")
    until = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    res = store.silence_bulk(body.ids, until, body.actor, reason)
    return {"ok": True, "silenced_until": until.isoformat(), **res}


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


@app.post("/alert/api/maintenance/prune")
def prune(days: int = Query(default=30, ge=1, le=3650)) -> dict:
    """数据生命周期：清理已恢复告警与执行记录。由 ZebraJob 的 alert.prune 定时调用。"""
    return store.prune(days)


@app.post("/alert/api/incidents/reconcile")
def incidents_reconcile() -> dict:
    """事件对账：计数按成员重算 + 关闭没有未恢复成员的事件。

    幂等，可随时跑。定时任务每天跑一次；TTL 清理与陈旧判死后也会自动触发，
    否则「成员被删干净的事件」会永远挂在「进行中事件」里。
    """
    return incident.reconcile()


@app.post("/alert/api/maintenance/stale")
def stale(hours: int = Query(default=24, ge=1, le=2160),
          source: str | None = Query(default=None),
          force: bool = Query(default=False),
          dry: bool = Query(default=True),
          kinds: str = Query(default="", description="逗号分隔的 signal_kind，如 job_failure,probe")) -> dict:
    """陈旧 firing 告警清理。默认 dry=1 只报数量，动手需要 source 或 force=1。

    `kinds` 是给定时任务用的安全阀：只判死机器产生的告警，人工与 webhook 的不碰。
    """
    k = [x.strip() for x in kinds.split(",") if x.strip()] or None
    return store.stale_resolve(hours=hours, source=source, force=force, dry=dry, kinds=k)


# ---------------- 处置编排（playbook） ----------------
class PlaybookBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    match: dict[str, Any] = Field(default_factory=dict)
    job_name: str
    cooldown_minutes: int = Field(default=30, ge=0, le=10080)
    enabled: bool = True


@app.get("/alert/api/playbooks")
def list_playbooks() -> dict:
    return {"items": playbooks.list_playbooks()}


@app.post("/alert/api/playbooks", status_code=201)
def create_playbook(body: PlaybookBody) -> dict:
    try:
        return playbooks.create_playbook(body.model_dump())
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/alert/api/playbooks/{playbook_id}")
def delete_playbook(playbook_id: int) -> dict:
    if not playbooks.delete_playbook(playbook_id):
        raise HTTPException(status_code=404, detail="playbook not found")
    return {"ok": True, "id": playbook_id}


@app.get("/alert/api/playbook-runs")
def playbook_runs(limit: int = Query(default=50, ge=1, le=500)) -> dict:
    return {"items": playbooks.recent_runs(limit)}


# ---------------- 每日摘要（P2 + 抖动） ----------------
@app.post("/alert/api/digest/send")
def send_digest(hours: int = Query(default=24, ge=1, le=168),
                dry: bool = Query(default=False)) -> dict:
    """把 P2 与抖动告警汇总成一条消息，替代逐条推送。

    dry=1 只返回将要发送的文本（排障/验收用），不真的发。
    """
    with db.conn() as c, c.cursor() as cur:
        cur.execute(
            """SELECT id, name, service, environment, severity, status, repeat_count, flip_count
               FROM alerts
               WHERE last_seen_at > now() - (%s || ' hours')::interval
                 AND status = 'firing'
                 AND (severity = 'P2' OR flapping)
               ORDER BY flapping DESC, severity, last_seen_at DESC
               LIMIT 60""",
            (hours,),
        )
        rows = cur.fetchall()
    if not rows:
        return {"count": 0, "sent": False, "text": ""}

    flappy = [r for r in rows if r[7] and int(r[7]) >= 3]
    quiet = [r for r in rows if not (r[7] and int(r[7]) >= 3)]
    lines = [f"📋 **告警摘要（近 {hours} 小时）**：抖动 {len(flappy)} 条 · P2 {len(quiet)} 条"]
    if flappy:
        lines.append("__抖动（建议修规则，不是逐条处理）__")
        for r in flappy[:10]:
            lines.append(f"- {r[2] or '-'}/{r[3] or '-'} {r[1]}：翻转 {r[7]} 次，重复 {r[6]} 次")
    if quiet:
        lines.append("__P2（趋势/容量类）__")
        for r in quiet[:10]:
            lines.append(f"- {r[2] or '-'}/{r[3] or '-'} {r[1]}：重复 {r[6]} 次")
    text = "\n".join(lines)

    if dry:
        return {"count": len(rows), "sent": False, "text": text}
    ok, err = notify.send_feishu(text)
    return {"count": len(rows), "sent": ok, "error": err, "text": text}


@app.get("/alert/api/noise")
def noise(hours: int = Query(default=24, ge=1, le=720), limit: int = Query(default=10, ge=1, le=50)) -> dict:
    """噪声排名：按翻转次数与重复次数排序，用来找「该去修的那条规则」。"""
    return {"items": store.noise_top(hours, limit), "hours": hours}


class NoiseSilenceBody(BaseModel):
    service: str = ""
    name: str = ""
    hours: int = Field(default=24, ge=1, le=720)
    scope: str = "alert"            # alert = 只静默这条规则；service = 整个服务


@app.post("/alert/api/noise/silence-draft")
def noise_silence_draft(body: NoiseSilenceBody) -> dict:
    """把噪声 Top 的一行变成静默草案，并统计会命中多少条。

    不做自动静默：静默是把告警按下去，误静默一条 P0 的代价比噪声本身大得多。
    这里只把 matchers 和目标数量摆出来，由人确认后调 /alert/api/silences 落库。
    """
    if body.scope not in ("alert", "service"):
        raise HTTPException(status_code=400, detail="scope 只能是 alert 或 service")
    return store.noise_silence_draft(body.service, body.name, body.hours, body.scope)


# ---------------- 字段映射模板（新接一个源不用改代码） ----------------
class MappingBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = ""
    source_kind: str = "generic"
    mapping: dict = Field(default_factory=dict)
    enabled: bool = True


@app.get("/alert/api/mappings")
def list_mappings() -> dict:
    return {"items": store.list_mappings()}


@app.put("/alert/api/mappings")
def put_mapping(body: MappingBody) -> dict:
    """新建或更新模板（幂等：同名覆盖）。"""
    return store.upsert_mapping(body.name, body.description, body.source_kind, body.mapping, body.enabled)


@app.delete("/alert/api/mappings/{name}")
def del_mapping(name: str) -> dict:
    if not store.delete_mapping(name):
        raise HTTPException(status_code=404, detail="mapping not found")
    return {"ok": True, "name": name}


class InferBody(BaseModel):
    source_kind: str = "generic"
    sample: Any = None


class PreviewBody(BaseModel):
    mapping: dict = Field(default_factory=dict)
    sample: Any = None


@app.post("/alert/api/mappings/infer")
def infer_mapping(body: InferBody) -> dict:
    """从一条真实样例推断映射草案。**不落库**：用户看到结果并且试跑通过后才保存。

    规则引擎（app/infer.py），不走模型——接告警这条链路不能依赖模型可用性。
    """
    if body.sample is None:
        raise HTTPException(status_code=400, detail="缺少样例 payload")
    try:
        return infer.draft(body.source_kind, body.sample)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"样例无法解析：{exc}") from exc


@app.post("/alert/api/mappings/preview")
def preview_mapping(body: PreviewBody) -> dict:
    """试跑：用"还没保存的草案"翻译样例，返回会生成什么告警。不落库、不推送。"""
    if body.sample is None:
        raise HTTPException(status_code=400, detail="缺少样例 payload")
    items = mapping.to_generic_items(body.sample, body.mapping or {})
    normalized = normalize.normalize_generic({"alerts": items}) if items else []
    keep = (
        "name", "severity", "service", "environment", "entity_kind", "entity_id",
        "status", "summary", "fingerprint", "labels",
    )
    return {
        "item_count": len(items),
        "count": len(normalized),
        "normalized": [{k: n.get(k) for k in keep} for n in normalized],
        "note": "" if items else "模板没有解析出任何条目：检查 items_path 与 fields",
    }


@app.post("/alert/api/mappings/{name}/test")
def test_mapping(name: str, payload: dict) -> dict:
    """试映射：给一份真实样本，看翻译成什么。不落库、不推送。

    这是「30 分钟接入新源」的关键：不用发真告警、不用等值班反馈，
    当场就能确认字段读对没有。
    """
    m = store.get_mapping(name)
    if not m:
        raise HTTPException(status_code=404, detail="mapping not found")
    items = mapping.to_generic_items(payload, m.get("mapping") or {})
    normalized = normalize.normalize_generic({"alerts": items}) if items else []
    return {
        "count": len(normalized),
        "normalized": [
            {k: v for k, v in n.items() if k in ("name", "severity", "service", "environment", "entity_kind", "entity_id", "status", "summary", "fingerprint")}
            for n in normalized
        ],
    }


@app.post("/alert/api/ingest/map/{name}")
def ingest_mapped(name: str, payload: dict, x_alert_token: str | None = Header(default=None)) -> dict:
    """按模板接入：该源直接往这个地址发原生 payload 即可。"""
    require_token(x_alert_token)
    m = store.get_mapping(name)
    if not m:
        raise HTTPException(status_code=404, detail="mapping not found")
    if not m.get("enabled", True):
        raise HTTPException(status_code=409, detail="mapping disabled")
    items = mapping.to_generic_items(payload, m.get("mapping") or {})
    if not items:
        return {"source": name, "results": [], "note": "模板没有解析出任何条目，检查 items_path / fields"}
    normalized = normalize.normalize_generic({"alerts": items})
    results = signals.process_alerts(name, m.get("source_kind") or "generic", normalized)
    return {"source": name, "results": results}


# ---------------- 告警质量度量 ----------------
@app.get("/alert/api/metrics")
def metrics(hours: int = Query(default=24, ge=1, le=720)) -> dict:
    """回答「降噪到底有没有用」——数量看不出来，得看质量。

    指标口径（都写清楚，避免各自解释）：
      total           窗口内新入库的告警条数（含已恢复）
      suppressed_ratio 被父告警压住的比例（越高说明层级噪声越多）
      flapping_ratio  抖动告警占比（反复恢复又触发）
      dedup_ratio     平均重复次数（同一条被反复报了几次 → 去重省下的推送量）
      mtta_minutes    平均确认时延（ack_at - starts_at）
      mttr_minutes    平均恢复时延（ends_at - starts_at）
      short_lived_ratio 5 分钟内就恢复的占比：偏高通常意味着规则过于敏感
    """
    with db.conn() as c, c.cursor() as cur:
        cur.execute(
            """SELECT count(*) FILTER (WHERE true) AS total,
                      count(*) FILTER (WHERE suppressed_by IS NOT NULL) AS suppressed,
                      count(*) FILTER (WHERE flapping) AS flapping,
                      count(*) FILTER (WHERE ends_at IS NOT NULL AND ends_at - starts_at < interval '5 minutes') AS short_lived,
                      coalesce(avg(repeat_count), 0) AS avg_repeat,
                      coalesce(avg(EXTRACT(EPOCH FROM (ack_at - starts_at)) / 60.0)
                               FILTER (WHERE ack_at IS NOT NULL), 0) AS mtta_min,
                      coalesce(avg(EXTRACT(EPOCH FROM (ends_at - starts_at)) / 60.0)
                               FILTER (WHERE ends_at IS NOT NULL), 0) AS mttr_min
               FROM alerts
               WHERE starts_at > now() - (%s || ' hours')::interval""",
            (hours,),
        )
        r = cur.fetchone()
        total = int(r[0] or 0)
        cur.execute(
            """SELECT coalesce(service, '-') AS service,
                      count(*) AS n,
                      count(*) FILTER (WHERE flapping) AS flap,
                      coalesce(avg(repeat_count), 0) AS avg_repeat
               FROM alerts
               WHERE starts_at > now() - (%s || ' hours')::interval
               GROUP BY 1 ORDER BY n DESC LIMIT 8""",
            (hours,),
        )
        by_service = [
            {"service": x[0], "count": int(x[1]), "flapping": int(x[2]), "avg_repeat": round(float(x[3]), 2)}
            for x in cur.fetchall()
        ]

    def ratio(a, b):
        return round(a / b, 4) if b else 0.0

    return {
        "window_hours": hours,
        "total": total,
        "suppressed_ratio": ratio(int(r[1] or 0), total),
        "flapping_ratio": ratio(int(r[2] or 0), total),
        "short_lived_ratio": ratio(int(r[3] or 0), total),
        "avg_repeat": round(float(r[4] or 0), 2),
        "mtta_minutes": round(float(r[5] or 0), 1),
        "mttr_minutes": round(float(r[6] or 0), 1),
        "by_service": by_service,
    }


# ---------------- 通道 / 路由 / 值班表 ----------------
class ChannelBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    kind: str = "feishu"
    config: dict = Field(default_factory=dict)
    description: str = ""
    enabled: bool = True


class RouteBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    priority: int = 100
    matcher: dict = Field(default_factory=dict)
    channel_names: list[str] = Field(default_factory=list)
    enabled: bool = True


class RotationBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    members: list[str] = Field(default_factory=list)
    timezone: str = "Asia/Shanghai"
    start_date: str | None = None
    enabled: bool = True
    period_hours: int = 24          # 兼容老字段；period_unit 给了就以 unit 为准
    handoff_time: str = "09:00"     # 交接时刻（本地时区）
    period_unit: str | None = None  # hour | day | week | month
    period_count: int | None = None  # 每几个单位换一班
    workdays_only: bool = False     # 只在工作日交接（仅日周期生效）


class OverrideBody(BaseModel):
    rotation_name: str
    member: str
    start_at: str                   # ISO8601，带时区最佳
    end_at: str
    reason: str = ""
    # reject = 时段冲突就 409（默认）；replace = 先清掉重叠的换班再写
    on_conflict: str = "reject"


@app.get("/alert/api/channels")
def list_channels() -> dict:
    return {"items": store.list_channels()}


@app.put("/alert/api/channels")
def put_channel(body: ChannelBody) -> dict:
    return store.upsert_channel(body.name, body.kind, body.config, body.description, body.enabled)


@app.delete("/alert/api/channels/{name}")
def del_channel(name: str) -> dict:
    if not store.delete_channel(name):
        raise HTTPException(status_code=404, detail="channel not found")
    return {"ok": True, "name": name}


@app.get("/alert/api/channels/health")
def channels_health(hours: int = Query(default=24, ge=1, le=720)) -> dict:
    """每个通道的推送成功率（默认 24h）。

    口径：只算 sent / failed。skipped 是静默、抖动抑制、冷却——那是策略生效，
    把它算成失败会让「降噪做得好」看起来像「通道坏了」。
    """
    items = store.channel_health(hours)
    return {"hours": hours, "items": items,
            "summary": {
                "channels": len(items),
                "attempted": sum(i["attempted"] or 0 for i in items),
                "failed": sum(i["failed"] or 0 for i in items),
                "worst": min((i for i in items if i.get("success_rate") is not None),
                             key=lambda i: i["success_rate"], default=None),
            }}


@app.get("/alert/api/metrics/series")
def metrics_series(hours: int = Query(default=24, ge=6, le=720)) -> dict:
    """按小时分桶的告警趋势（新触发 / 已恢复），首页那张图用它。"""
    return {"hours": hours, "points": store.metrics_series(hours)}


@app.get("/alert/api/routes")
def list_routes() -> dict:
    return {"items": store.list_routes()}


@app.put("/alert/api/routes")
def put_route(body: RouteBody) -> dict:
    return store.upsert_route(body.name, body.priority, body.matcher, body.channel_names, body.enabled)


@app.delete("/alert/api/routes/{name}")
def del_route(name: str) -> dict:
    if not store.delete_route(name):
        raise HTTPException(status_code=404, detail="route not found")
    return {"ok": True, "name": name}


@app.get("/alert/api/oncall")
def list_oncall() -> dict:
    """值班表 + 现在是谁（班次轮换 + 临时换班优先）。"""
    items = store.list_rotations()
    overrides = store.list_overrides()
    hol = store.holiday_map()
    out = []
    for r in items:
        unit, count = routing.period_of(r)
        out.append({**r, "period_unit": unit, "period_count": count,
                    "today": routing.current_oncall(r, overrides=overrides, holidays=hol)})
    return {"items": out, "overrides": overrides}


@app.put("/alert/api/oncall")
def put_oncall(body: RotationBody) -> dict:
    row = store.upsert_rotation(body.name, body.members, body.timezone, body.start_date,
                                body.enabled, body.period_hours, body.handoff_time,
                                body.period_unit, body.period_count, body.workdays_only)
    return {**row, "today": routing.current_oncall(row, overrides=store.list_overrides())}


@app.get("/alert/api/oncall/overrides")
def list_overrides(rotation_name: str | None = Query(default=None)) -> dict:
    return {"items": store.list_overrides(rotation_name)}


@app.post("/alert/api/oncall/overrides")
def create_override(body: OverrideBody) -> dict:
    """临时换班：覆盖时间段内直接由指定人值班（优先于轮换）。

    时段冲突默认拒绝（409）——两条换班并存时「谁值班」取决于查询顺序，
    这种错没人会主动发现，所以宁可不写。
    """
    replaced = 0
    if body.on_conflict == "replace":
        # 「替换」是显式动作：先把重叠的换班删掉再写，避免两条记录并存导致
        # 「现在谁值班」取决于查询顺序。replaced 数量要回给前端看到。
        replaced = store.delete_overrides_between(body.rotation_name, body.start_at, body.end_at)
    try:
        row = store.add_override(body.rotation_name, body.member, body.start_at, body.end_at,
                                 body.reason, allow_conflict=replaced > 0)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if replaced:
        row = {**row, "replaced": replaced}
    try:
        notify.send_shift_change(body.rotation_name, body.member,
                                 datetime.fromisoformat(body.start_at),
                                 datetime.fromisoformat(body.end_at), body.reason)
    except Exception as exc:  # noqa: BLE001
        log.warning("值班变更通知失败（不影响改班本身）：%s", exc)
    return row


@app.delete("/alert/api/oncall/overrides/{override_id}")
def remove_override(override_id: int) -> dict:
    if not store.delete_override(override_id):
        raise HTTPException(status_code=404, detail="override not found")
    return {"ok": True, "id": override_id}


@app.delete("/alert/api/oncall/{name}")
def del_oncall(name: str) -> dict:
    if not store.delete_rotation(name):
        raise HTTPException(status_code=404, detail="rotation not found")
    return {"ok": True, "name": name}


@app.post("/alert/api/routes/preview")
def preview_route(payload: dict) -> dict:
    """按一份告警样本试路由：命中哪条、发给哪些通道、当前值班是谁。

    配路由最怕「以为配上了其实没命中」，这里不发消息就能验证。
    """
    routes = store.list_routes()
    names, route_name = routing.pick_channels(payload, routes)
    channels = store.channels_by_names(names) if names else []
    oncall = routing.oncall_for_service(str(payload.get("service") or ""), store.list_rotations(),
                                       store.list_overrides())
    return {
        "matched_route": route_name,
        "channels": [c["name"] for c in channels] or ["default(fallback)"],
        "oncall": (oncall or {}).get("member", ""),
        "rotation": (oncall or {}).get("rotation", ""),
    }


class ContactBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    channel: str = Field(default="feishu", max_length=32)
    external_id: str = Field(min_length=1, max_length=128)
    note: str = ""
    enabled: bool = True


@app.get("/alert/api/contacts")
def list_contacts() -> dict:
    """值班人 → 通道外部 ID（飞书 open_id 等）。没有绑定就只发纯文本，不猜。"""
    return {"items": store.list_contacts()}


@app.put("/alert/api/contacts")
def put_contact(body: ContactBody) -> dict:
    return store.upsert_contact(body.name, body.channel, body.external_id, body.note, body.enabled)


@app.delete("/alert/api/contacts/{name}")
def delete_contact(name: str, channel: str = Query(default="feishu")) -> dict:
    if not store.delete_contact(name, channel):
        raise HTTPException(status_code=404, detail="contact not found")
    return {"ok": True, "name": name, "channel": channel}


@app.get("/alert/api/contacts/lookup")
def lookup_contact(name: str = Query(...), channel: str = Query(default="feishu")) -> dict:
    ext = store.contact_lookup(name, channel)
    return {"name": name, "channel": channel, "external_id": ext, "bound": bool(ext)}


class HolidayBody(BaseModel):
    day: str = Field(min_length=8, max_length=10)   # YYYY-MM-DD
    name: str = ""
    kind: str = "holiday"                            # holiday 休息 / workday 调休上班
    note: str = ""


@app.get("/alert/api/oncall/holidays")
def list_holidays(from_date: str | None = Query(default=None, alias="from"),
                  to_date: str | None = Query(default=None, alias="to")) -> dict:
    items = store.list_holidays(from_date, to_date)
    return {"items": items, "count": len(items),
            "holidays": sum(1 for i in items if i["kind"] == "holiday"),
            "workdays": sum(1 for i in items if i["kind"] == "workday")}


@app.put("/alert/api/oncall/holidays")
def put_holiday(body: HolidayBody) -> dict:
    if body.kind not in ("holiday", "workday"):
        raise HTTPException(status_code=400, detail="kind 只能是 holiday 或 workday")
    return store.upsert_holiday(body.day, body.name, body.kind, body.note)


class HolidayBatchBody(BaseModel):
    items: list[HolidayBody] = []
    overwrite: bool = True


@app.post("/alert/api/oncall/holidays/batch")
def put_holidays_batch(body: HolidayBatchBody) -> dict:
    """批量写入节假日/调休。

    逐个 PUT 会让「导入春节 7 天」变成 7 次请求、7 次弹窗；这里一次写完。
    overwrite=False 时跳过已存在的日期，用于「补录」而不是「覆盖」。
    """
    if not body.items:
        raise HTTPException(status_code=400, detail="items 为空")
    bad = [i.day for i in body.items if i.kind not in ("holiday", "workday")]
    if bad:
        raise HTTPException(status_code=400, detail=f"kind 只能是 holiday 或 workday：{bad[:3]}")
    existing = {h["day"] for h in store.list_holidays()}
    written, skipped = 0, 0
    for item in body.items:
        if not body.overwrite and item.day in existing:
            skipped += 1
            continue
        store.upsert_holiday(item.day, item.name, item.kind, item.note)
        written += 1
    return {"ok": True, "written": written, "skipped": skipped, "total": len(body.items)}


@app.delete("/alert/api/oncall/holidays/{day}")
def delete_holiday(day: str) -> dict:
    if not store.delete_holiday(day):
        raise HTTPException(status_code=404, detail="not found")
    return {"ok": True, "day": day}


@app.get("/alert/api/oncall/calendar")
def oncall_calendar(rotation: str = Query(...), start: str = Query(...), end: str = Query(...)) -> dict:
    """日历数据：按天铺开班次（日/周/月三个维度共用同一份数据）。

    start/end 用 YYYY-MM-DD（本地时区），返回每天每一班由谁值。
    """
    row = next((r for r in store.list_rotations() if r["name"] == rotation), None)
    if not row:
        raise HTTPException(status_code=404, detail="rotation not found")
    try:
        d0 = datetime.fromisoformat(start[:10]).replace(tzinfo=timezone(timedelta(hours=8)))
        d1 = datetime.fromisoformat(end[:10]).replace(tzinfo=timezone(timedelta(hours=8))) + timedelta(days=1)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"日期格式应为 YYYY-MM-DD：{exc}") from exc
    overrides = store.list_overrides(rotation)
    hol_rows = store.list_holidays(start[:10], end[:10])
    hol = {r["day"]: r["kind"] for r in hol_rows}
    shifts = routing.shifts_between(row, d0, d1, overrides, holidays=hol)

    days: dict[str, dict] = {}
    cur = d0
    while cur < d1:
        key = cur.date().isoformat()
        days[key] = {"date": key, "shifts": []}
        cur += timedelta(days=1)

    # 一个班次可能横跨很多天（每周/每月一换必须铺满），所以按「覆盖到的每一天」展开，
    # 而不是只记在它开始的那一天——否则月视图里除交接日以外全是空白。
    for sh in shifts:
        seg_start, seg_end = sh["start"], sh["end"]
        day = seg_start.replace(hour=0, minute=0, second=0, microsecond=0)
        while day < seg_end:
            key = day.date().isoformat()
            if key in days:
                piece_start = max(seg_start, day)
                piece_end = min(seg_end, day + timedelta(days=1))
                days[key]["shifts"].append({
                    "member": sh["member"], "override": sh["override"],
                    "start": piece_start.isoformat(), "end": piece_end.isoformat(),
                    "origin_start": sh["origin_start"].isoformat(),
                    "origin_end": sh["origin_end"].isoformat(),
                })
            day += timedelta(days=1)

    holiday_info = {r["day"]: r for r in hol_rows}
    for d in days.values():
        dd = datetime.fromisoformat(d["date"]).date()
        info = holiday_info.get(d["date"])
        d["working_day"] = routing.is_working_day(dd, hol)
        d["holiday"] = (info or {}).get("name") or ""
        d["day_kind"] = (info or {}).get("kind") or ("weekend" if dd.weekday() >= 5 else "")
        if not d["shifts"]:
            d.update({"member": "", "override": False, "multi_shift": False})
            continue
        # 当天归属：优先取「这天开始的班次」，否则取覆盖中午那一段的班次
        starting = [x for x in d["shifts"] if x["origin_start"][:10] == d["date"]]
        pick = starting[0] if starting else d["shifts"][0]
        d["member"] = pick["member"]
        d["override"] = any(x["override"] for x in d["shifts"])
        # 「多班」只算当天开出的班次：跨夜延续的上一班不算，否则每个交接日都会误标
        d["multi_shift"] = len({x["member"] for x in starting}) > 1
    unit, count = routing.period_of(row)
    return {"rotation": rotation, "period_unit": unit, "period_count": count,
            "period_hours": row.get("period_hours"),
            "handoff_time": row.get("handoff_time"), "members": row.get("members") or [],
            "start": start, "end": end, "days": [days[k] for k in sorted(days)]}


class AssignBody(BaseModel):
    rotation_name: str
    member: str
    date: str | None = None          # 只改某一天（本地日）
    start_at: str | None = None      # 或改指定时段（ISO8601）
    end_at: str | None = None


@app.put("/alert/api/oncall/assign")
def assign_oncall(body: AssignBody) -> dict:
    """直接在日历上改某人某天（或某时段）值班。

    实现是「先清掉该时段已有的换班记录，再写一条新的」——
    日历上点一下就该生效，不该出现两条互相打架的覆盖记录。
    """
    row = next((r for r in store.list_rotations() if r["name"] == body.rotation_name), None)
    if not row:
        raise HTTPException(status_code=404, detail="rotation not found")
    tz = timezone(timedelta(hours=8))
    if body.start_at and body.end_at:
        start_dt = datetime.fromisoformat(body.start_at)
        end_dt = datetime.fromisoformat(body.end_at)
    elif body.date:
        d = datetime.fromisoformat(body.date[:10]).replace(tzinfo=tz)
        # 「改某天的班」= 改这一天开出的班次，而不是 00:00-24:00。
        # 09:00 交接时，11-26 的班是 11-26 09:00 → 11-27 09:00；否则 11-25 的夜班会被连带换掉。
        shifts = [s for s in routing.shifts_between(row, d, d + timedelta(days=1),
                                                    store.list_overrides(body.rotation_name),
                                                    holidays=store.holiday_map())
                  if s["origin_start"].date() == d.date()]
        if shifts:
            start_dt = min(s["origin_start"] for s in shifts)
            unit, count = routing.period_of(row)
            end_dt = routing.add_units(max(s["origin_start"] for s in shifts), unit, count)
        else:
            start_dt, end_dt = d, d + timedelta(days=1)
    else:
        raise HTTPException(status_code=400, detail="需要 date 或 start_at/end_at")
    removed = store.delete_overrides_between(body.rotation_name, start_dt, end_dt)
    created = store.add_override(body.rotation_name, body.member, start_dt.isoformat(),
                                 end_dt.isoformat(), "日历上直接改班", allow_conflict=True)
    # 改完必须告诉被改到的人：不通知，等于这次改班没发生
    pushed = []
    try:
        pushed = notify.send_shift_change(body.rotation_name, body.member,
                                          start_dt, end_dt, "日历上直接改班", removed)
    except Exception as exc:  # noqa: BLE001 —— 推送失败不能回滚改班
        log.warning("值班变更通知失败（不影响改班本身）：%s", exc)
    return {"ok": True, "removed": removed, "override": created, "notified": pushed}


@app.get("/alert/api/stats")
def stats() -> dict:
    return store.stats()


@app.post("/alert/api/probes/tick")
def probes_tick(limit: int = Query(default=20, ge=1, le=200)) -> dict:
    """由 ZebraJob 定时驱动：执行到期探测目标。

    ZebraAlert 不再自己起线程（ZEBRA_ALERT_INTERNAL_SCHED=0），
    执行历史统一落在 ZebraJob 的 job_runs 里，「这一轮到底跑没跑」可查。
    """
    return probe.tick_once(limit)


@app.post("/alert/api/escalate/run")
def run_escalation(minutes: int | None = None) -> dict:
    return {"escalated": escalate.sweep_once(minutes)}
