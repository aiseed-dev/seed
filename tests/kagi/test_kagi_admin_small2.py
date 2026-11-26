"""検-031 の残り（管理者の token を置く・外す事を机の記録に）と、操作の名 gate の人の言葉。"""

import json

from test_kagi_admin import TOKEN, _dir

from kagi import admin


def _recs(d):
    return [json.loads(x) for x in (d / "audit.log").read_text("utf-8").splitlines()]


def test_place_and_forget_admin_token_are_noted(tmp_path):
    d, env = _dir(tmp_path)
    assert admin.place_conn(d, "https://seed.example/", TOKEN, env=env) is None
    assert admin.load_conn(d).url == "https://seed.example"
    assert admin.forget_conn_noted(d, env=env) is None
    assert admin.load_conn(d) is None
    text = (d / "audit.log").read_text("utf-8")
    assert TOKEN not in text
    recs = _recs(d)
    assert [r["action"] for r in recs] == ["seed.admin_token.save", "seed.admin_token.forget"]
    assert all(r["actor"] == "kakari" and "seed.example" in r["detail"] for r in recs)


def test_place_refused_writes_nothing(tmp_path):
    d, env = _dir(tmp_path)
    try:
        admin.place_conn(d, "http://seed.example/", TOKEN, env=env)
    except admin.Refused:
        pass
    else:
        raise AssertionError("http を通した")
    assert not (d / "audit.log").exists()


def test_forget_without_conn_writes_nothing(tmp_path):
    d, env = _dir(tmp_path)
    assert admin.forget_conn_noted(d, env=env) is None
    assert not (d / "audit.log").exists()


def test_gate_action_has_words():
    view = admin.audit_view(
        {"lines": [{"ts": "2026-11-26T09:00:00", "actor": "?", "action": "gate", "detail": "止めた"}]}
    )
    assert view["rows"][0][2] != "gate"
    assert view["rows"][0][2].startswith("門: ")
