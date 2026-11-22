"""配置全部来自环境变量，默认值面向本机开发栈（PG 15432）。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


@dataclass
class Settings:
    dsn: str = os.getenv(
        "ZEBRA_ALERT_DSN",
        "postgresql://zebra:zebra@127.0.0.1:15432/zebra_alert",
    )
    # 关联变更用：只读连 zebra_cicd
    cicd_dsn: str = os.getenv(
        "ZEBRA_ALERT_CICD_DSN",
        "postgresql://zebra:zebra@127.0.0.1:15432/zebra_cicd",
    )
    feishu_webhook: str = os.getenv("ZEBRA_ALERT_FEISHU_WEBHOOK", "").strip()
    feishu_secret: str = os.getenv("ZEBRA_ALERT_FEISHU_SECRET", "").strip()
    # ZebraJob 地址：告警命中 playbook 时调它启动处置编排（空 = 不触发）
    job_url: str = os.getenv("ZEBRA_ALERT_JOB_URL", "http://127.0.0.1:4128").rstrip("/")
    # 入站令牌：留空 = 不校验（本地开发）；生产必须配
    ingest_token: str = os.getenv("ZEBRA_ALERT_INGEST_TOKEN", "").strip()
    # 拓扑关联：向平台（agent_api 4125）取服务依赖快照，用于算「影响面」。
    # 需要一个只读服务账号的 JWT——ZebraAlert 不存拓扑，只取快照。
    topology_url: str = os.getenv("ZEBRA_ALERT_TOPOLOGY_URL", "http://127.0.0.1:4125/api/topology").strip()
    rbac_url: str = os.getenv("ZEBRA_ALERT_RBAC_URL", "http://127.0.0.1:4121").rstrip("/")
    svc_user: str = os.getenv("ZEBRA_ALERT_SVC_USER", "").strip()
    svc_password: str = os.getenv("ZEBRA_ALERT_SVC_PASSWORD", "").strip()
    topology_ttl: int = _int("ZEBRA_ALERT_TOPOLOGY_TTL", 300)
    repeat_minutes: int = _int("ZEBRA_ALERT_REPEAT_MIN", 30)
    escalate_minutes: int = _int("ZEBRA_ALERT_ESCALATE_MIN", 10)
    correlate_hours: int = _int("ZEBRA_ALERT_CORRELATE_HOURS", 6)
    autoinit: bool = os.getenv("ZEBRA_ALERT_AUTOINIT", "0").strip() in ("1", "true", "yes")
    # 内置线程调度（探测 tick / 升级扫描）。
    # 接 ZebraJob 后置 0：由统一调度器 HTTP 驱动，避免两套调度各跑一次。
    internal_scheduler: bool = os.getenv("ZEBRA_ALERT_INTERNAL_SCHED", "1").strip() in ("1", "true", "yes")
    routes_raw: str = os.getenv(
        "ZEBRA_ALERT_ROUTES",
        '{"P0":{"targets":["feishu"],"at_all":true},"P1":{"targets":["feishu"]},"P2":{"targets":[]}}',
    )

    @property
    def routes(self) -> dict:
        try:
            return json.loads(self.routes_raw)
        except json.JSONDecodeError:
            return {"P0": {"targets": ["feishu"], "at_all": True}, "P1": {"targets": ["feishu"]}, "P2": {"targets": []}}


settings = Settings()
