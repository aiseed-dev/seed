# SPDX-License-Identifier: AGPL-3.0-or-later
"""パスキーの問いの値と受け取りコードの持ち主（検-059、検-062 の 4）。

持ち主は番地を limits.net_of で揃えた物（IPv6 は /64 で一つ）。問いの値が無い・期限切れの断り（state）は、
間違いに数えない（押し出された本人が止められない）。鍵の番号が無い・署名が合わない方は今まで通り数える。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from softkey import SoftKey

from seed import lookup as L
from seed.server import gate
from seed.server import passkey as PK
from seed.server.main import create_app
from seed.server.settings import Settings

URL = "http://localhost:8010"
VICTIM = "203.0.113.5"
NET = "2001:db8:1:2::"  # 一つの回線の /64


@pytest.fixture(autouse=True)
def no_lookup(monkeypatch):
    monkeypatch.setattr(L, "_load", lambda: None)
    L.clear_cache()
    yield
    L.clear_cache()


@pytest.fixture
def keyfile(tmp_path, monkeypatch) -> Path:
    k = tmp_path / "log-key"
    k.write_bytes(b"r4-passkey-test-key-not-a-secret")
    os.chmod(k, 0o600)
    monkeypatch.setenv("KAGI_LOG_KEY_FILE", str(k))
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    return k


@pytest.fixture
def ledger(tmp_path) -> Path:
    return tmp_path / "gate" / "tokens.json"


@pytest.fixture
def server(tmp_path, ledger, keyfile):
    s = Settings(
        api_key=None,
        public_dir=tmp_path / "public",
        daily_usd=20.0,
        daily_reads=200,
        per_token_reads=10,
        per_ip_reads=20,
        model="claude-opus-5-5",
        skill_dir=tmp_path / "no-skill",
        tokens_path=ledger,
        audit_path=tmp_path / "audit.log",
        public_url=URL,
        publish_review=False,
    )
    return create_app(s)


def at(app, ip: str) -> TestClient:
    return TestClient(app, client=(ip, 40000))


def options(c: TestClient) -> dict:
    r = c.post("/api/passkey/login/options")
    assert r.status_code == 200, r.text
    return r.json()


def register(c: TestClient, code: str, key: SoftKey) -> None:
    o = c.post("/api/passkey/register/options", headers={"x-seed-invite": code}).json()
    r = c.post(
        "/api/passkey/register/verify",
        headers={"x-seed-invite": code},
        json={"state": o["state"], "credential": key.register(o["options"])},
    )
    assert r.status_code == 200, r.text


# ---- 検-059 の 1 持ち主を /64 で一つに


def test_one_ipv6_net_cannot_fill_the_challenges(server):
    """一つの /64 の中で番地を替えて問いを取っても、持ち主は一つ（前は番地ごとに 20 個ずつ、1000 個まで埋まった）。"""
    for i in range(1, PK.OWNER_KEEP + 15):
        options(at(server, f"{NET}{i:x}"))
    assert len(server.state.passkey_pending) == PK.OWNER_KEEP


def test_owner_given_to_pending_is_the_net(server, ledger):
    code = gate.add(ledger, "来た人", ["enroll"], 7)
    c = at(server, f"{NET}abcd")
    options(c)
    c.post("/api/passkey/register/options", headers={"x-seed-invite": code})
    owners = {v[3] for _, v in server.state.passkey_pending._items.values()}
    assert owners == {"2001:db8:1:2::/64"}


# ---- 検-059 の 2 state の断りは数えない


def test_lost_challenge_is_not_counted_as_a_miss(server, ledger):
    """問いの値を押し出された・期限が切れた本人が何度押し直しても、正しい token は止まらない。"""
    token = gate.add(ledger, "なかま", ["member"], 7)
    c = at(server, VICTIM)
    for _ in range(gate_tries(server) + 3):
        r = c.post("/api/passkey/login/verify", json={"state": "gone", "credential": {"id": "AAAA"}})
        assert r.status_code == 403 and r.json()["reason"] == "state"
    assert c.get("/api/whoami", headers={"x-seed-invite": token}).status_code == 200
    assert c.post("/api/passkey/login/options").status_code == 200


def test_lost_register_challenge_is_not_counted(server, ledger):
    token = gate.add(ledger, "なかま", ["member"], 7)
    code = gate.add(ledger, "来た人", ["enroll"], 7)
    c = at(server, VICTIM)
    for _ in range(gate_tries(server) + 3):
        r = c.post("/api/passkey/register/verify", headers={"x-seed-invite": code}, json={"state": "gone"})
        assert r.status_code == 403 and r.json()["reason"] == "state"
    assert c.get("/api/whoami", headers={"x-seed-invite": token}).status_code == 200


def test_unknown_key_is_still_counted(server, ledger):
    """鍵の番号が台帳に無い答えは、今まで通り間違いに数える（10 回で止まる）。"""
    token = gate.add(ledger, "なかま", ["member"], 7)
    c = at(server, VICTIM)
    stranger = SoftKey()
    stranger.user = b"someone"
    for _ in range(gate_tries(server)):
        o = options(c)
        r = c.post(
            "/api/passkey/login/verify",
            json={"state": o["state"], "credential": stranger.login(o["options"])},
        )
        assert r.status_code == 403 and r.json()["reason"] == "unknown"
    assert c.get("/api/whoami", headers={"x-seed-invite": token}).status_code == 429


def gate_tries(app) -> int:
    return app.state.settings.tries.tries


# ---- 検-062 の 4 受け取りコードの持ち主ごとの上限


def test_pickups_keep_others_codes():
    """一人の持ち主が何度入っても、ほかの人の生きている受け取りコードを押し出せない。"""
    s = PK.Pickups(keep=PK.OWNER_KEEP + 5)
    other = s.issue("ほかの人", ["member"], "cid-o", owner="198.51.100.7")
    for _ in range(PK.OWNER_KEEP * 3):
        s.issue("試す人", ["member"], "cid-x", owner="2001:db8:9::/64")
    assert len(s) == PK.OWNER_KEEP + 1
    assert s.take(other) == ("ほかの人", ["member"], "cid-o")


def test_pickups_owner_keeps_the_newest():
    s = PK.Pickups()
    codes = [s.issue("n", ["member"], "c", owner="x") for _ in range(PK.OWNER_KEEP + 3)]
    assert s.take(codes[0]) is None and s.take(codes[-1]) == ("n", ["member"], "c")
    free = [s.issue("m", ["member"]) for _ in range(PK.OWNER_KEEP + 3)]  # 持ち主の無い物は数えない
    assert all(s.take(c) is not None for c in free)


def test_login_gives_the_net_as_the_pickup_owner(server, ledger):
    code = gate.add(ledger, "来た人", ["enroll"], 7)
    key = SoftKey()
    register(at(server, VICTIM), code, key)
    victim = at(server, VICTIM)
    o = options(victim)
    mine = victim.post(
        "/api/passkey/login/verify", json={"state": o["state"], "credential": key.login(o["options"])}
    ).json()["code"]
    for i in range(1, PK.OWNER_KEEP + 6):
        c = at(server, f"{NET}{i:x}")
        o = options(c)
        r = c.post(
            "/api/passkey/login/verify", json={"state": o["state"], "credential": key.login(o["options"])}
        )
        assert r.status_code == 200, r.text
    assert len(server.state.passkey_pickups) == PK.OWNER_KEEP + 1
    assert victim.post("/api/passkey/claim", json={"code": mine}).status_code == 200
