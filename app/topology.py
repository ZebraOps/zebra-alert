"""告警 ↔ 拓扑关联：算出「这条告警会影响谁」。

边界（重要）：ZebraAlert 不存拓扑。拓扑是平台的资产（agent_api 的 /api/topology），
这里只做两件事：取快照 → 算影响面 → 把**快照**存到这条告警上。

两个必须存快照的理由：
1. 事后复盘要的是「当时的影响面」。拓扑会变（加了个服务、拆了个库），现查得到的是今天。
2. 告警高峰期不能让每条告警都阻塞在一次拓扑查询上。

匹配策略：告警的 `service` 先按精确 id/title 匹配节点，匹配不上再按包含关系兜底；
都对不上就没有影响面（宁可不显示，也不要瞎猜一个「受影响服务」）。
"""
from __future__ import annotations

import time
from typing import Any

import httpx

from .config import settings

_token: dict[str, Any] = {"value": "", "exp": 0.0}
_snapshot: dict[str, Any] = {"value": None, "exp": 0.0}


def enabled() -> bool:
    return bool(settings.topology_url and settings.svc_user and settings.svc_password)


def _token_value() -> str:
    now = time.time()
    if _token["value"] and now < _token["exp"]:
        return _token["value"]
    r = httpx.post(
        f"{settings.rbac_url}/rbac/login/access-token",
        json={"username": settings.svc_user, "password": settings.svc_password},
        timeout=8,
    )
    r.raise_for_status()
    tok = (r.json().get("data") or {}).get("token") or ""
    if not tok:
        raise RuntimeError("服务账号登录失败：未取到 token")
    # 保守按 20 分钟刷新，避免踩到过期边界
    _token["value"], _token["exp"] = tok, now + 20 * 60
    return tok


def snapshot(force: bool = False) -> dict | None:
    """取拓扑快照（默认缓存 5 分钟）。失败返回 None，绝不抛给调用方。"""
    if not enabled():
        return None
    now = time.time()
    if not force and _snapshot["value"] and now < _snapshot["exp"]:
        return _snapshot["value"]
    try:
        r = httpx.get(
            settings.topology_url,
            headers={"Authorization": f"Bearer {_token_value()}"},
            timeout=10,
        )
        if r.status_code != 200:
            return _snapshot["value"]
        data = r.json()
        _snapshot["value"] = data
        _snapshot["exp"] = now + max(30, settings.topology_ttl)
        return data
    except Exception:  # noqa: BLE001 —— 拓扑拿不到不能影响告警主流程
        return _snapshot["value"]


def _index(snap: dict) -> tuple[dict[str, dict], dict[str, set[str]], dict[str, set[str]]]:
    nodes = {str(n.get("id")): n for n in (snap.get("nodes") or [])}
    down: dict[str, set[str]] = {k: set() for k in nodes}
    up: dict[str, set[str]] = {k: set() for k in nodes}
    for e in snap.get("edges") or []:
        a, b = str(e.get("from")), str(e.get("to"))
        if a in nodes and b in nodes:
            down[a].add(b)   # a → b：a 挂了会影响 b
            up[b].add(a)
    return nodes, down, up


def _reach(start: str, graph: dict[str, set[str]]) -> list[str]:
    seen: set[str] = set()
    stack = list(graph.get(start) or [])
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(graph.get(cur) or [])
    seen.discard(start)
    return sorted(seen)


def _match_node(service: str, nodes: dict[str, dict]) -> str | None:
    if not service:
        return None
    s = service.strip().lower()
    for nid, node in nodes.items():
        if nid.lower() == s or str(node.get("title") or "").lower() == s:
            return nid
    # 兜底：包含关系（如 go-demo-api ↔ api）
    for nid, node in nodes.items():
        hay = f"{nid} {node.get('title') or ''} {node.get('sub') or ''}".lower()
        if s and s in hay:
            return nid
    return None


def impact_of(service: str) -> dict | None:
    """返回这条服务的影响面快照；拿不到拓扑或匹配不到节点时返回 None。"""
    snap = snapshot()
    if not snap:
        return None
    nodes, down, up = _index(snap)
    nid = _match_node(service, nodes)
    if not nid:
        return None
    # 边方向是「调用方向」：a→b 表示 a 调 b。
    # 所以「谁会被影响」= 能到达它的节点（调用它的那些，up 集合）；
    # 「它依赖谁」= 它能到达的节点（down 集合）。
    affected = _reach(nid, up)
    depends_on = _reach(nid, down)
    affected_direct = sorted(up.get(nid) or [])

    def names(ids: list[str]) -> list[str]:
        return [str((nodes.get(i) or {}).get("title") or i) for i in ids]

    return {
        "node": nid,
        "node_title": str((nodes.get(nid) or {}).get("title") or nid),
        "state": (nodes.get(nid) or {}).get("state"),
        "affected": names(affected),
        "affected_direct": names(affected_direct),
        "depends_on": names(depends_on),
        "impact_count": len(affected),
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
