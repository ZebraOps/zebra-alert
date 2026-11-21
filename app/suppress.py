"""父告警抑制子告警。

规则（刻意保持简单、可解释）：
- 父：`entity_kind` 是 host / node / cluster 且正在 firing。
- 子：`labels` 里 `host` 或 `node` 等于父的 `entity_id`，或父本身就是它的上游实体。
- 父一出现，子告警标 `suppressed_by`；父恢复后全部释放并重新判定推送。

两个取舍：
1. 没有标签就不抑制。误抑制会让人漏掉真故障，比多推几条严重得多。
2. 抑制不等于丢弃：子告警仍然入库、仍然可查，只是不单独推送、在列表里标出「被 X 抑制」。
   父恢复后如果子还在 firing，会作为新事件重新推送——那才是真正需要处理的那条。
"""
from __future__ import annotations

from typing import Any

from . import store

PARENT_KINDS = ("host", "node", "cluster")
CHILD_KEYS = ("host", "node", "cluster")


def _labels(row: dict[str, Any]) -> dict[str, Any]:
    labels = row.get("labels") or {}
    return labels if isinstance(labels, dict) else {}


def match_parent(child: dict[str, Any], parents: list[dict[str, Any]]) -> dict[str, Any] | None:
    """找这条子告警的父告警（取最严重的那个）。

    子不要求「实体类型不是 host」——服务级告警经常也带 host 标签，实体却算到 service。
    真正的要求是：**实体不同**（避免自己压自己），且标签指向父实体。
    """
    labels = _labels(child)
    child_host = labels.get("host") or labels.get("node") or child.get("host")
    if not child_host:
        return None
    best = None
    rank = {"P0": 0, "P1": 1, "P2": 2}
    for p in parents:
        if (p.get("entity_kind") or "") not in PARENT_KINDS:
            continue
        if str(p.get("entity_id") or "") != str(child_host):
            continue
        if p.get("id") == child.get("id"):
            continue
        # 同一条实体不算父子（自己压自己没有意义）
        if (p.get("entity_kind"), p.get("entity_id")) == (child.get("entity_kind"), child.get("entity_id")):
            continue
        if best is None or rank.get(p.get("severity"), 9) < rank.get(best.get("severity"), 9):
            best = p
    return best


def apply(rows: list[dict[str, Any]]) -> int:
    """对一批刚入库的告警做抑制判定，返回被抑制的条数。"""
    parents = [r for r in rows if (r.get("entity_kind") or "") in PARENT_KINDS and r.get("status") == "firing"]
    if not parents:
        # 本批没有父，但库里可能已经有（例如父先来、子后到）
        parents = store.firing_parents()

    suppressed = 0
    for r in rows:
        if r.get("status") != "firing" or r.get("suppressed_by"):
            continue
        parent = match_parent(r, parents)
        if parent:
            store.set_suppressed(int(r["id"]), int(parent["id"]))
            r["suppressed_by"] = parent["id"]
            suppressed += 1
    return suppressed


def release(parent_id: int) -> list[dict[str, Any]]:
    """父恢复：释放它压住的子告警，返回被释放的行（调用方决定要不要重新推送）。"""
    return store.release_suppressed(parent_id)


def sweep_for_parent(parent: dict[str, Any]) -> int:
    """父告警「后到」时补压已经存在的子告警。

    没有这一步，抑制就只对「父先到」的时序有效——而真实故障里
    往往是 pod 先报、节点后报，正好是最需要抑制的那一半。
    """
    if (parent.get("entity_kind") or "") not in PARENT_KINDS or parent.get("status") != "firing":
        return 0
    host = str(parent.get("entity_id") or "")
    if not host:
        return 0
    n = 0
    for child in store.firing_children_of(host):
        store.set_suppressed(int(child["id"]), int(parent["id"]))
        n += 1
    return n
