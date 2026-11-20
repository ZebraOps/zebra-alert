"""P0 未确认升级（D3 的一部分）。

每 30 秒扫一次：P0、firing、未确认、未静默、未升级、已持续超过 escalate_minutes
→ 标记 escalated_at 并再推一次。
"""

from __future__ import annotations

import logging
import threading
import time

from . import notify, store

log = logging.getLogger("zebraalert.escalate")

_interval = 30
_stop = threading.Event()


def sweep_once(minutes: int | None = None) -> list[int]:
    from .config import settings

    escalated: list[int] = []
    for row in store.stale_unacked(minutes or settings.escalate_minutes):
        results = notify.deliver(row, "escalated")
        store.mark_escalated(int(row["id"]))
        store.add_event(int(row["id"]), "escalated", "", {"results": results})
        escalated.append(int(row["id"]))
    return escalated


def _loop() -> None:
    while not _stop.wait(_interval):
        try:
            ids = sweep_once()
            if ids:
                log.info("升级 %s 条未确认 P0: %s", len(ids), ids)
        except Exception as exc:  # noqa: BLE001 —— 后台线程不能死
            log.warning("升级扫描失败: %s", exc)


def start() -> None:
    t = threading.Thread(target=_loop, name="alert-escalator", daemon=True)
    t.start()
    log.info("升级扫描已启动（%ss 一次）", _interval)


def stop() -> None:
    _stop.set()
