"""信号处理主流程：归一化后的信号 → 入库 → 关联 → 静默判定 → 推送。

被动接入（ingest 接口）和主动探测（probe 调度）都走这里，
这是「两条腿共用一套处理」的硬约束——否则探测出来的告警会有第二套去重和通知规则。
"""

from __future__ import annotations

import logging
from typing import Any

from . import correlate, notify, playbooks, silence, store

log = logging.getLogger("zebraalert.signals")


def process_alerts(source_name: str, source_kind: str, alerts: list[dict[str, Any]]) -> list[dict]:
    """alerts 必须是 normalize 输出的统一结构（或 probe 构造的同构 dict）。"""
    if not alerts:
        return []

    source_id = store.ensure_source(source_name, source_kind)
    all_silences = store.active_silences()
    results: list[dict] = []

    for a in alerts:
        row, action = store.upsert_alert(source_id, a)

        # 变更关联只在新触发时做：恢复/重复不再查 CICD
        if action == "ingested" and row["status"] == "firing":
            changes = correlate.find_recent_changes(row.get("service") or "", row.get("environment") or "")
            if changes:
                store.set_related_changes(int(row["id"]), changes)
                row["related_changes"] = changes

        hit = silence.silenced_by(all_silences, row.get("labels") or {})
        if hit:
            store.set_silenced(int(row["id"]), hit["ends_at"], "silence:" + str(hit["id"]), hit.get("reason") or "")
            row["silenced_until"] = hit["ends_at"]

        push: list[dict] = []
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

        # 告警 → 处置编排（只在 ingest/reopen 时点火，且受冷却约束）
        playbook_hits = playbooks.trigger_for(row, action)

        results.append(
            {
                "id": int(row["id"]),
                "playbooks": playbook_hits,
                "action": action,
                "severity": row["severity"],
                "signal_kind": row.get("signal_kind"),
                "entity": f"{row.get('entity_kind') or '-'}:{row.get('entity_id') or '-'}",
                "service": row.get("service"),
                "silenced": bool(row.get("silenced_until")),
                "related_changes": len(row.get("related_changes") or []),
                "push": push,
            }
        )
    return results
