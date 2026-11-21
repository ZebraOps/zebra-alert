"""主动探测（Probe Engine）。

三条设计原则：
1. **探测结果 = 信号**：不走独立通知链路，直接喂 signals.process_alerts，
   享受同一套去重、静默、变更关联、升级。
2. **抖动抑制在状态机里**：连续 N 次失败才算故障，连续 M 次成功才算恢复。
   只看单次结果的话，一次网络抖动就会制造告警风暴（这是自建探测最常见的翻车点）。
3. **配置驱动**：目标、间隔、阈值都在库里，改完下一轮就生效，不需要改代码或重启。
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from datetime import datetime, timezone

import httpx

from . import normalize, signals, store
from .db import conn

log = logging.getLogger("zebraalert.probe")

SIGNAL_PROBE = "probe"
_ADVISORY_LOCK = 918273  # 多副本时只让一个实例跑调度
_stop = threading.Event()


# --------------------------------------------------------------- executors
def _exec_http(cfg: dict, timeout: float) -> tuple[bool, int | None, str, dict]:
    url = str(cfg.get("url") or "")
    if not url:
        return False, None, "config.url 缺失", {}
    method = str(cfg.get("method") or "GET").upper()
    expect = cfg.get("expect_status")
    contains = cfg.get("contains")
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as c:
            r = c.request(method, url, headers=cfg.get("headers") or {})
        ok = True
        if expect is not None:
            if isinstance(expect, list):
                ok = r.status_code in [int(x) for x in expect]
            else:
                ok = r.status_code == int(expect)
        if ok and contains:
            ok = str(contains) in r.text
        return ok, r.status_code, "" if ok else f"断言未通过 status={r.status_code}", {"body_len": len(r.text)}
    except Exception as exc:  # noqa: BLE001
        return False, None, f"{type(exc).__name__}: {exc}"[:300], {}


def _exec_tcp(cfg: dict, timeout: float) -> tuple[bool, int | None, str, dict]:
    host = str(cfg.get("host") or "")
    port = int(cfg.get("port") or 0)
    if not host or not port:
        return False, None, "config.host/port 缺失", {}
    started = time.time()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
        return True, port, "", {"connect_ms": int((time.time() - started) * 1000)}
    except Exception as exc:  # noqa: BLE001
        return False, port, f"{type(exc).__name__}: {exc}"[:300], {}


def _exec_promql(cfg: dict, timeout: float) -> tuple[bool, int | None, str, dict]:
    """查 Prometheus/VictoriaMetrics：expr 的结果与 threshold 比较。

    mode: gt（大于阈值算故障）/ lt / eq / eq0（等于 0 算故障，常用于「目标是否存在」）
    """
    base = str(cfg.get("url") or "").rstrip("/")
    expr = str(cfg.get("expr") or "")
    if not base or not expr:
        return False, None, "config.url/expr 缺失", {}
    mode = str(cfg.get("mode") or "gt")
    threshold = float(cfg.get("threshold") or 0)
    try:
        with httpx.Client(timeout=timeout) as c:
            r = c.get(f"{base}/api/v1/query", params={"query": expr})
        body = r.json()
        result = (body.get("data") or {}).get("result") or []
        if not result:
            value = None
        else:
            value = float(result[0]["value"][1])
        if value is None:
            ok = mode == "eq0"  # 空结果：eq0 语义下算正常（没目标=没异常由调用方决定）
            return ok, r.status_code, "" if ok else "查询无结果", {"expr": expr}
        if mode == "gt":
            ok = value <= threshold
        elif mode == "lt":
            ok = value >= threshold
        elif mode == "eq0":
            ok = value != 0
        else:
            ok = value == threshold
        detail = {"expr": expr, "value": value, "threshold": threshold, "mode": mode}
        return ok, r.status_code, "" if ok else f"value={value} 未达阈值", detail
    except Exception as exc:  # noqa: BLE001
        return False, None, f"{type(exc).__name__}: {exc}"[:300], {}


EXECUTORS = {"http": _exec_http, "tcp": _exec_tcp, "promql": _exec_promql}


# --------------------------------------------------------------- state machine
def _fingerprint(target: dict) -> str:
    return normalize.fingerprint(["probe", target["name"], target.get("entity_id") or target["name"]])


def _record_run(target_id: int, ok: bool, status_code: int | None, error: str, detail: dict, duration_ms: int) -> None:
    with conn() as c, c.cursor() as cur:
        cur.execute(
            """INSERT INTO probe_runs (target_id, duration_ms, ok, status_code, error, detail)
               VALUES (%s, %s, %s, %s, %s, %s::jsonb)""",
            (target_id, duration_ms, ok, status_code, error[:500], json.dumps(detail, ensure_ascii=False)),
        )


def run_target(target: dict, now: datetime | None = None) -> dict:
    """执行一次探测并根据连败/连成更新状态，必要时发出/关闭信号。"""
    now = now or datetime.now(timezone.utc)
    executor = EXECUTORS[target["kind"]]
    started = time.time()
    ok, status_code, error, detail = executor(target.get("config") or {}, float(target["timeout_s"]))
    duration_ms = int((time.time() - started) * 1000)
    _record_run(int(target["id"]), ok, status_code, error, detail, duration_ms)

    fail_streak = 0 if ok else int(target["fail_streak"]) + 1
    ok_streak = int(target["ok_streak"]) + 1 if ok else 0
    fired = False
    resolved = False
    alert_id = target.get("alert_id")

    with conn() as c, c.cursor() as cur:
        cur.execute(
            """UPDATE probe_targets
               SET last_run_at=%s, last_status=%s, fail_streak=%s, ok_streak=%s,
                   last_error=%s, updated_at=now()
               WHERE id=%s""",
            (now, "ok" if ok else "fail", fail_streak, ok_streak, error[:500], target["id"]),
        )

    # 连败到阈值 → 发信号
    if fail_streak >= int(target["consecutive_fail"]) and (alert_id is None or not ok):
        alerts = [
            {
                "signal_kind": SIGNAL_PROBE,
                "entity_kind": target.get("entity_kind") or "service",
                "entity_id": target.get("entity_id") or target["name"],
                "source_ref": {"probe": target["name"], "kind": target["kind"]},
                "name": f"Probe {target['name']} failed",
                "severity": target["severity"],
                "service": target.get("entity_id") or target["name"],
                "environment": target.get("environment") or "",
                "summary": f"连续 {fail_streak} 次探测失败：{error or '断言未通过'}",
                "description": json.dumps(detail, ensure_ascii=False)[:500],
                "labels": {"target": target["name"], "probe_kind": target["kind"]},
                "annotations": {"error": error},
                "starts_at": now,
                "ends_at": None,
                "status": "firing",
                "fingerprint": _fingerprint(target),
            }
        ]
        res = signals.process_alerts(f"probe:{target['name']}", "probe", alerts)
        if res:
            with conn() as c, c.cursor() as cur:
                cur.execute("UPDATE probe_targets SET alert_id=%s WHERE id=%s", (res[0]["id"], target["id"]))
        # fired 只表示「本轮新产生/重开了告警」，重复送达不算，否则每轮都报 fired 会误导演读
        fired = any(r["action"] in ("ingested", "reopened") for r in res)

    # 连胜到阈值 → 关信号
    if ok and ok_streak >= int(target["consecutive_ok"]) and alert_id:
        alerts = [
            {
                "signal_kind": SIGNAL_PROBE,
                "entity_kind": target.get("entity_kind") or "service",
                "entity_id": target.get("entity_id") or target["name"],
                "source_ref": {"probe": target["name"], "kind": target["kind"]},
                "name": f"Probe {target['name']} failed",
                "severity": target["severity"],
                "service": target.get("entity_id") or target["name"],
                "environment": target.get("environment") or "",
                "summary": f"已恢复（连续 {ok_streak} 次成功）",
                "description": "",
                "labels": {"target": target["name"], "probe_kind": target["kind"]},
                "annotations": {},
                "starts_at": now,
                "ends_at": now,
                "status": "resolved",
                "fingerprint": _fingerprint(target),
            }
        ]
        signals.process_alerts(f"probe:{target['name']}", "probe", alerts)
        with conn() as c, c.cursor() as cur:
            cur.execute("UPDATE probe_targets SET alert_id=NULL WHERE id=%s", (target["id"],))
        resolved = True

    return {"target": target["name"], "ok": ok, "status_code": status_code, "error": error,
            "fail_streak": fail_streak, "ok_streak": ok_streak, "fired": fired, "resolved": resolved,
            "duration_ms": duration_ms, "detail": detail}


def due_targets() -> list[dict]:
    with conn() as c, c.cursor(cursor_factory=_dict_cursor()) as cur:
        cur.execute(
            """SELECT * FROM probe_targets
               WHERE enabled
                 AND (last_run_at IS NULL OR last_run_at < now() - (interval_s || ' seconds')::interval)
               ORDER BY last_run_at NULLS FIRST
               LIMIT 20"""
        )
        return [dict(r) for r in cur.fetchall()]


def _dict_cursor():
    import psycopg2.extras

    return psycopg2.extras.RealDictCursor


TICK_LEASE = "probe-tick"
TICK_LEASE_TTL = 60  # 秒：一轮 tick 正常几秒内结束，留足余量


def _acquire_tick_lease() -> bool:
    """租约锁：比 advisory lock 安全（后者是会话级，连接回池后不会释放 → 锁泄漏）。"""
    import socket

    holder = f"{socket.gethostname()}-{__import__('os').getpid()}"
    with conn() as c, c.cursor() as cur:
        cur.execute(
            """INSERT INTO probe_tick_lease (name, holder, expires_at)
               VALUES (%s, %s, now() + (%s || ' seconds')::interval)
               ON CONFLICT (name) DO UPDATE
                 SET holder = EXCLUDED.holder, expires_at = EXCLUDED.expires_at
                 WHERE probe_tick_lease.expires_at < now() OR probe_tick_lease.holder = EXCLUDED.holder
               RETURNING holder""",
            (TICK_LEASE, holder, TICK_LEASE_TTL),
        )
        row = cur.fetchone()
        return bool(row and row[0] == holder)


def _release_tick_lease() -> None:
    with conn() as c, c.cursor() as cur:
        cur.execute("UPDATE probe_tick_lease SET expires_at = now() WHERE name = %s", (TICK_LEASE,))


def _tick() -> list[dict]:
    if not _acquire_tick_lease():
        return []
    out = []
    for target in due_targets():
        try:
            out.append(run_target(target))
        except Exception as exc:  # noqa: BLE001 —— 单个目标出错不能停掉调度
            log.warning("探测 %s 执行失败: %s", target.get("name"), exc)
    return out


def tick_once(limit: int = 20) -> dict:
    """执行一轮到期探测（供外部调度器调用）。拿不到租约说明上一轮还没跑完，直接返回。"""
    if not _acquire_tick_lease():
        return {"ran": 0, "skipped": "locked", "fired": [], "resolved": []}
    ran, fired, resolved = 0, [], []
    for target in due_targets()[:limit]:
        try:
            r = run_target(target)
            ran += 1
            if r["fired"]:
                fired.append(r["target"])
            if r["resolved"]:
                resolved.append(r["target"])
        except Exception as exc:  # noqa: BLE001
            log.warning("探测 %s 执行失败: %s", target.get("name"), exc)
    _release_tick_lease()
    return {"ran": ran, "skipped": "", "fired": fired, "resolved": resolved}


def _loop(interval: float = 5.0) -> None:
    while not _stop.wait(interval):
        try:
            done = _tick()
            for r in done:
                if r["fired"] or r["resolved"]:
                    log.info("probe %s ok=%s fired=%s resolved=%s", r["target"], r["ok"], r["fired"], r["resolved"])
        except Exception as exc:  # noqa: BLE001
            log.warning("调度循环异常: %s", exc)


def start() -> None:
    t = threading.Thread(target=_loop, name="alert-probe", daemon=True)
    t.start()
    log.info("探测调度已启动（5s 一次 tick）")


def stop() -> None:
    _stop.set()


# --------------------------------------------------------------- CRUD（配置驱动）
def list_targets() -> list[dict]:
    with conn() as c, c.cursor(cursor_factory=_dict_cursor()) as cur:
        cur.execute("SELECT * FROM probe_targets ORDER BY id")
        return [dict(r) for r in cur.fetchall()]


def get_target(target_id: int) -> dict | None:
    with conn() as c, c.cursor(cursor_factory=_dict_cursor()) as cur:
        cur.execute("SELECT * FROM probe_targets WHERE id=%s", (target_id,))
        row = cur.fetchone()
        return dict(row) if row else None


def create_target(body: dict) -> dict:
    with conn() as c, c.cursor(cursor_factory=_dict_cursor()) as cur:
        cur.execute(
            """INSERT INTO probe_targets
               (name, kind, config, interval_s, timeout_s, severity, consecutive_fail, consecutive_ok,
                entity_kind, entity_id, environment, enabled)
               VALUES (%s,%s,%s::jsonb,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               RETURNING *""",
            (body["name"], body["kind"], json.dumps(body.get("config") or {}, ensure_ascii=False),
             body.get("interval_s", 60), body.get("timeout_s", 5), body.get("severity", "P1"),
             body.get("consecutive_fail", 2), body.get("consecutive_ok", 1),
             body.get("entity_kind", "service"), body.get("entity_id", ""),
             body.get("environment", ""), body.get("enabled", True)),
        )
        return dict(cur.fetchone())


def update_target(target_id: int, body: dict) -> dict | None:
    allowed = ("name", "kind", "config", "interval_s", "timeout_s", "severity", "consecutive_fail",
               "consecutive_ok", "entity_kind", "entity_id", "environment", "enabled")
    sets, args = [], []
    for k in allowed:
        if k in body:
            sets.append(f"{k} = %s" + ("::jsonb" if k == "config" else ""))
            args.append(json.dumps(body[k], ensure_ascii=False) if k == "config" else body[k])
    if not sets:
        return get_target(target_id)
    args.append(target_id)
    with conn() as c, c.cursor(cursor_factory=_dict_cursor()) as cur:
        cur.execute(f"UPDATE probe_targets SET {', '.join(sets)}, updated_at=now() WHERE id=%s RETURNING *", args)
        row = cur.fetchone()
        return dict(row) if row else None


def delete_target(target_id: int) -> bool:
    with conn() as c, c.cursor() as cur:
        cur.execute("DELETE FROM probe_targets WHERE id=%s", (target_id,))
        return cur.rowcount > 0


def recent_runs(target_id: int, limit: int = 20) -> list[dict]:
    with conn() as c, c.cursor(cursor_factory=_dict_cursor()) as cur:
        cur.execute(
            "SELECT * FROM probe_runs WHERE target_id=%s ORDER BY started_at DESC LIMIT %s",
            (target_id, max(1, min(limit, 200))),
        )
        return [dict(r) for r in cur.fetchall()]
