"""噪声 → 静默：把「哪条规则在刷屏」翻译成可执行的 matcher。

为什么单独成一个模块：静默只能按 **labels** 匹配（见 silence.py），而噪声排名是按
service/name 聚合出来的。两者之间的翻译如果写错，结果是「静默了一个不存在的组合」——
表面静默成功、告警照推，这种错只能靠上线后复发现。

所以这里只做纯函数：给一组真实出现过的 label 键名，产出 matcher，再由调用方用
真实的匹配函数数一遍命中条数，不数不落库。
"""
from __future__ import annotations

from . import silence

# 表达「同一件事」的键名候选，按可信度排。alertname 是 Prometheus 惯例，
# name/title 是自建 webhook 常见的写法。
NAME_KEYS = ("alertname", "name", "title", "rule")
SERVICE_KEYS = ("service", "app", "job", "application")


def build_matchers(label_keys: set[str], service: str, name: str, scope: str = "alert") -> list[dict]:
    """产出 matcher 列表。返回空列表表示「这套 labels 表达不了」，调用方要如实告知用户。"""
    keys = {str(k) for k in label_keys}
    matchers: list[dict] = []

    if scope == "service":
        for key in SERVICE_KEYS:
            if key in keys and service:
                return [{"name": key, "value": service, "isRegex": False}]
        return []

    for key in NAME_KEYS:
        if key in keys and name:
            matchers.append({"name": key, "value": name, "isRegex": False})
            break
    # 再叠一层服务：同名规则在不同服务下往往是两件事，只按名字静默会误伤
    for key in SERVICE_KEYS:
        if key in keys and service:
            matchers.append({"name": key, "value": service, "isRegex": False})
            break
    return matchers


def count_matching(matchers: list[dict], label_rows: list[dict]) -> int:
    """用真实的匹配函数数一遍：静默草案命中几条。"""
    if not matchers:
        return 0
    probe = {"matchers": matchers}
    return sum(1 for labels in label_rows if silence.matches(probe, labels or {}))
