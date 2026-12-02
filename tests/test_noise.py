"""噪声 → 静默草案：翻译成 matcher，再用真实匹配函数数命中数。"""
from app import noise, silence

LABELS = [
    {"alertname": "HighErrorRate", "service": "pos", "severity": "critical"},
    {"alertname": "HighErrorRate", "service": "pos", "severity": "critical"},
    {"alertname": "DiskFull", "service": "db", "severity": "warning"},
]


def test_alert_scope_prefers_alertname_and_adds_service():
    m = noise.build_matchers({"alertname", "service"}, "pos", "HighErrorRate", "alert")
    assert m == [
        {"name": "alertname", "value": "HighErrorRate", "isRegex": False},
        {"name": "service", "value": "pos", "isRegex": False},
    ]


def test_same_rule_name_in_two_services_not_confused():
    """只按名字静默会误伤另一个服务的同名规则，所以草案必须带上 service。"""
    m = noise.build_matchers({"alertname", "service"}, "pos", "HighErrorRate", "alert")
    hit = noise.count_matching(m, LABELS)
    assert hit == 2  # 只命中 pos 的两条，db 的那条不命中


def test_service_scope_covers_whole_service():
    m = noise.build_matchers({"alertname", "service"}, "pos", "", "service")
    assert m == [{"name": "service", "value": "pos", "isRegex": False}]
    assert noise.count_matching(m, LABELS) == 2


def test_falls_back_to_name_key_when_no_alertname():
    m = noise.build_matchers({"name", "app"}, "pay", "回调超时", "alert")
    assert m[0] == {"name": "name", "value": "回调超时", "isRegex": False}
    assert m[1] == {"name": "app", "value": "pay", "isRegex": False}


def test_no_usable_key_returns_empty():
    """表达不了就返回空，调用方必须如实告知，而不是发一个什么都不匹配的静默。"""
    assert noise.build_matchers({"pod", "namespace"}, "pos", "X", "alert") == []
    assert noise.count_matching([], LABELS) == 0


def test_count_matching_uses_real_silence_matcher():
    assert noise.count_matching([{"name": "severity", "value": "warning", "isRegex": False}], LABELS) == 1
    # 正则也算
    assert noise.count_matching([{"name": "alertname", "value": "High.*", "isRegex": True}], LABELS) == 2
    # 匹配函数本身保证空 matcher 不静默任何东西
    assert silence.matches({"matchers": []}, LABELS[0]) is False
