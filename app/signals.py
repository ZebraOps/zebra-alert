"""信号处理主流程：归一化后的信号 → 入库 → 关联 → 静默判定 → 推送。

被动接入（ingest 接口）和主动探测（probe 调度）都走这里，
这是「两条腿共用一套处理」的硬约束——否则探测出来的告警会有第二套去重和通知规则。
"""

from __future__ import annotations

import logging
from typing import Any

from . import correlate, incident, notify, playbooks, silence, store, suppress, topology

log = logging.getLogger("zebraalert.signals")


def process_alerts(source_name: str, source_kind: str, alerts: list[dict[str, Any]]) -> list[dict]:
    """alerts 必须是 normalize 输出的统一结构（或 probe 构造的同构 dict）。"""
    if not alerts:
        return []

    source_id = store.ensure_source(source_name, source_kind)
    all_silences = store.active_silences()
    results: list[dict] = []

    # 父告警抑制：父先到就压住后到的子；子先到也由这里补压（库里已有父）
    parents: list[dict] | None = None

    for a in alerts:
        row, action = store.upsert_alert(source_id, a)

        # 「恢复」但没有对应告警：忽略（见 store.upsert_alert 里的说明）
        if action == "resolved_unknown":
            results.append({"id": None, "name": a.get("name"), "action": "ignored",
                            "note": "恢复事件没有对应的触发记录"})
            continue

        # 事件聚合：把这条告警挂到「一次故障」上（repeat 也算一次 activity）
        if row["status"] == "firing" and action in ("ingested", "reopened", "repeated"):
            try:
                row["incident_id"] = incident.attach(row)
            except Exception as exc:  # noqa: BLE001 —— 聚合失败不能挡住告警本身
                log.warning("事件聚合失败 alert=%s: %s", row.get("id"), exc)

        # 拓扑关联：算一次「影响面」并存快照（仅新触发；重复/恢复不重复计算）
        if action == "ingested" and row["status"] == "firing" and (row.get("service") or ""):
            impact = topology.impact_of(str(row.get("service")))
            if impact:
                store.set_topology(int(row["id"]), impact)
                row["related_topology"] = impact

        # 变更关联只在新触发时做：恢复/重复不再查 CICD
        if action == "ingested" and row["status"] == "firing":
            changes = correlate.find_recent_changes(row.get("service") or "", row.get("environment") or "")
            if changes:
                store.set_related_changes(int(row["id"]), changes)
                row["related_changes"] = changes

        # 父告警抑制判定（先于推送：被抑制的子告警不单独通知）
        if row["status"] == "firing" and not row.get("suppressed_by"):
            if parents is None:
                parents = store.firing_parents()
            parent = suppress.match_parent(row, parents)
            if parent:
                store.set_suppressed(int(row["id"]), int(parent["id"]))
                row["suppressed_by"] = parent["id"]
        # 反过来：这条本身就是父告警时，补压已经在响的子告警（pod 先报、节点后报很常见）
        if row["status"] == "firing" and not row.get("suppressed_by"):
            swept = suppress.sweep_for_parent(row)
            if swept:
                row["suppressed_children"] = swept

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
            try:
                incident.detach_on_resolve(row)
            except Exception as exc:  # noqa: BLE001
                log.warning("事件关闭失败 alert=%s: %s", row.get("id"), exc)
            ok, why = notify.should_notify(row, "resolved")
            if ok:
                push = notify.deliver(row, "resolved")

        # 告警 → 处置编排（只在 ingest/reopen 时点火，且受冷却约束）
        playbook_hits = [] if row.get("suppressed_by") else playbooks.trigger_for(row, action)

        # 父级恢复：释放它压住的子告警，仍然 firing 的重新推一次（那才是要处理的那条）
        if action == "resolved" and (row.get("entity_kind") or "") in suppress.PARENT_KINDS:
            for child in suppress.release(int(row["id"])):
                ok, why = notify.should_notify(child, "firing")
                if ok:
                    notify.deliver(child, "firing")
                else:
                    store.record_notification(int(child["id"]), "route", child.get("severity") or "", "skipped", why, {})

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
