"""事件聚合的分组键与窗口判定（不连库的部分）。"""
from app import incident


def test_key_groups_by_service_and_env():
    assert incident._key({"service": "postgres", "environment": "prod"}) == "postgres|prod"
    assert incident._key({"service": "Postgres ", "environment": "PROD"}) == "postgres|prod"


def test_no_service_is_not_aggregated():
    """没服务名的告警不聚合：聚成一坨「其他」会把问题藏起来。"""
    assert incident._key({"service": "", "environment": "prod"}) == ""
    assert incident._key({"environment": "prod"}) == ""


def test_severity_keeps_the_worst():
    assert incident._worse("P0", "P2") == "P0"
    assert incident._worse("P2", "P1") == "P1"
    assert incident._worse("P1", "P1") == "P1"
