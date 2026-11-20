"""告警 → 最近变更 的关联（D2）。

只读 zebra_cicd：查最近 N 小时内、与告警服务名相同或相近的发布任务。
查不到就返回空列表——**关联失败不能让告警丢失**，这是硬要求。
"""

from __future__ import annotations

import logging
from contextlib import contextmanager

import psycopg2
import psycopg2.extras

from .config import settings

log = logging.getLogger("zebraalert.correlate")

SQL = """
SELECT t.id,
       t.status,
       COALESCE(t.deployment_name, '')            AS deployment_name,
       COALESCE(t.image_tag, '')                  AS image_tag,
       COALESCE(e.name, '')                       AS env_name,
       COALESCE(r.c_name, r.e_name, '')           AS project_name,
       t.created_at
FROM deploy_tasks t
LEFT JOIN environments e ON e.id = t.env_id
LEFT JOIN repos r        ON r.id = t.project_id
WHERE t.created_at > now() - (%s || ' hours')::interval
  AND (
        lower(COALESCE(t.deployment_name, '')) = lower(%s)
     OR lower(COALESCE(r.c_name, ''))          = lower(%s)
     OR lower(COALESCE(r.e_name, ''))          = lower(%s)
  )
ORDER BY t.created_at DESC
LIMIT 5
"""


@contextmanager
def _cicd_conn():
    c = psycopg2.connect(settings.cicd_dsn, connect_timeout=3)
    try:
        yield c
    finally:
        c.close()


def find_recent_changes(service: str, environment: str = "") -> list[dict]:
    """返回最近变更列表；任何异常都吞掉并记日志（关联是加分项，不是必经路径）。"""
    name = (service or "").strip()
    if not name:
        return []
    try:
        with _cicd_conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(SQL, (settings.correlate_hours, name, name, name))
            rows = [dict(r) for r in cur.fetchall()]
        out = []
        for r in rows:
            out.append(
                {
                    "task_id": int(r["id"]),
                    "status": r["status"],
                    "deployment": r["deployment_name"],
                    "version": r["image_tag"],
                    "environment": r["env_name"],
                    "project": r["project_name"],
                    "at": r["created_at"].isoformat(),
                }
            )
        # 环境能对上时优先展示：只是排序，不丢弃
        if environment:
            out.sort(key=lambda x: 0 if x["environment"].lower() == environment.lower() else 1)
        return out
    except Exception as exc:  # noqa: BLE001 —— 关联失败不影响主流程
        log.warning("关联变更失败（忽略）: %s", exc)
        return []
