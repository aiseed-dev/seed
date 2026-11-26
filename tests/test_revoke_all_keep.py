# SPDX-License-Identifier: AGPL-3.0-or-later
"""検-019: 「token を全部取り消す」は、押した token 一本だけを残す（同じ呼び名のほかの token も取り消す）。

漏れた管理者の token と本物が同じ呼び名でも、本物が押せば漏れた方は切れる。
"""

import json

import pytest
from fastapi.testclient import TestClient

from seed import lookup as L
from seed.server import gate
from seed.server.main import create_app
from seed.server.settings import Settings


@pytest.fixture(autouse=True)
def no_lookup(monkeypatch):
    monkeypatch.setattr(L, "_load", lambda: None)
    L.clear_cache()
    yield
    L.clear_cache()


def hdr(code):
    return {"X-Seed-Invite": code}


def make(tmp_path, ledger, **kw) -> Settings:
    return Settings(
        api_key=None,
        public_dir=tmp_path / "public",
        daily_usd=1.0,
        daily_reads=1,
        per_token_reads=1,
        per_ip_reads=1,
        model="m",
        skill_dir=tmp_path / "no-skill",
        invites={"inv-test-code-1234": "てすと"},
        open=False,
        tokens_path=ledger,
        **kw,
    )


def test_revoke_all_keeps_only_the_pressing_token(tmp_path):
    ledger = tmp_path / "etc" / "tokens.json"
    admin = gate.add(ledger, "動かす人", ["admin"], 90)
    # 同じ呼び名の、ほかの token（パスキーで受け取った物は同じ呼び名で何本でも出る）
    leaked = gate.add(ledger, "動かす人", ["admin"], 90, via=gate.VIA_PASSKEY)
    phone = gate.add(ledger, "動かす人", ["member"], 90, via=gate.VIA_PASSKEY)
    member = gate.add(ledger, "仲間", ["member"], 90)
    c = TestClient(create_app(make(tmp_path, ledger)))
    r = c.post("/api/admin/tokens/revoke_all", headers=hdr(admin))
    assert r.status_code == 200 and r.json() == {"revoked": 3}
    assert c.get("/api/whoami", headers=hdr(admin)).status_code == 200
    for code in (leaked, phone, member):
        assert c.get("/api/whoami", headers=hdr(code)).json()["reason"] == "revoked"


def test_the_leaked_token_pressing_first_cuts_the_real_one_and_keeps_itself(tmp_path):
    """押した方だけが残る。本物は、機械の上で呼び名ごと取り消して出し直す（運用の手）。"""
    ledger = tmp_path / "etc" / "tokens.json"
    real = gate.add(ledger, "動かす人", ["admin"], 90)
    leaked = gate.add(ledger, "動かす人", ["admin"], 90, via=gate.VIA_PASSKEY)
    c = TestClient(create_app(make(tmp_path, ledger)))
    assert c.post("/api/admin/tokens/revoke_all", headers=hdr(leaked)).json() == {"revoked": 1}
    assert c.get("/api/whoami", headers=hdr(real)).status_code == 403
    # 本物が後から押せば、漏れた方も切れる（呼び名で残さない）
    real2 = gate.add(ledger, "動かす人", ["admin"], 90)
    assert c.post("/api/admin/tokens/revoke_all", headers=hdr(real2)).json() == {"revoked": 1}
    assert c.get("/api/whoami", headers=hdr(leaked)).status_code == 403
    assert c.get("/api/whoami", headers=hdr(real2)).status_code == 200


def test_revoke_all_function_keeps_by_hash(tmp_path):
    ledger = tmp_path / "etc" / "tokens.json"
    a = gate.add(ledger, "a", ["admin"], 90)
    gate.add(ledger, "a", ["member"], 90, via=gate.VIA_PASSKEY)
    gate.add(ledger, "b", ["member"], 90)
    assert gate.revoke_all(ledger, gate.code_hash(a)) == 2
    rows = json.loads(ledger.read_text())["tokens"]
    assert [t["sha256"] for t in rows if not t.get("revoked")] == [gate.code_hash(a)]


def test_revoke_all_keeps_nothing_for_a_code_outside_the_ledger(tmp_path):
    """台帳に無いコード（招待コードの一覧の物）のハッシュでは、呼び名が同じ token も残さない。"""
    ledger = tmp_path / "etc" / "tokens.json"
    gate.add(ledger, "てすと", ["member"], 90)
    assert gate.revoke_all(ledger, gate.code_hash("inv-test-code-1234")) == 1
