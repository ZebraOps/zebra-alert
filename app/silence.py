"""静默匹配：matcher 为 {name, value, isRegex}，全部命中才算静默。"""

from __future__ import annotations

import re


def _one(labels: dict, m: dict) -> bool:
    name = str(m.get("name") or "")
    want = m.get("value")
    got = labels.get(name)
    if got is None:
        return False
    if m.get("isRegex"):
        try:
            return re.search(str(want), str(got)) is not None
        except re.error:
            return False
    return str(got) == str(want)


def matches(silence: dict, labels: dict) -> bool:
    matchers = silence.get("matchers") or []
    if not matchers:
        return False
    return all(_one(labels, m) for m in matchers)


def silenced_by(silences: list[dict], labels: dict) -> dict | None:
    for s in silences:
        if matches(s, labels):
            return s
    return None
