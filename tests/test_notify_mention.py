"""@ 到人的两个关键行为：语法正确、查不到绑定就不 @。"""
from app import notify


def test_at_tag_syntax():
    assert notify._at_tag("ou_abc", "大明") == '<at user_id="ou_abc">大明</at>'
    assert notify._at_tag("all", "所有人") == '<at user_id="all">所有人</at>'


def test_mentions_empty_when_unbound(monkeypatch):
    monkeypatch.setattr("app.store.contact_lookup", lambda name, channel: "")
    assert notify._mentions_for("大明", "feishu") == []


def test_mentions_uses_binding(monkeypatch):
    monkeypatch.setattr("app.store.contact_lookup", lambda name, channel: "ou_xyz")
    assert notify._mentions_for("大明", "feishu") == [("ou_xyz", "大明")]


def test_mentions_empty_without_member(monkeypatch):
    monkeypatch.setattr("app.store.contact_lookup", lambda name, channel: "ou_xyz")
    assert notify._mentions_for("", "feishu") == []
