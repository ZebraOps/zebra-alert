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
