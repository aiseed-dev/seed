# SPDX-License-Identifier: AGPL-3.0-or-later
"""パスキーのテスト（設計書 §5.22）: 登録用のコード → 登録 → 入る → 受け取りコード → token。

端末は tests/softkey.py のソフトの鍵。名は localhost、元は http://localhost:8010。
"""

import datetime as dt
import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from softkey import SoftKey, b64u

from seed import cli
from seed import lookup as L
from seed.server import gate, pages
from seed.server import passkey as PK
from seed.server.main import create_app
from seed.server.settings import Settings

URL = "http://localhost:8010"
INVITE = "inv-test-code-1234"


@pytest.fixture(autouse=True)
def no_lookup(monkeypatch):
    monkeypatch.setattr(L, "_load", lambda: None)
    L.clear_cache()
    yield
    L.clear_cache()


@pytest.fixture
def ledger(tmp_path) -> Path:
    return tmp_path / "gate" / "tokens.json"


@pytest.fixture
def keyfile(tmp_path, monkeypatch) -> Path:
    k = tmp_path / "log-key"
    k.write_bytes(b"passkey-test-key-not-a-secret-0")
    os.chmod(k, 0o600)
    monkeypatch.setenv("KAGI_LOG_KEY_FILE", str(k))
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    return k


def make(tmp_path, ledger, **kw) -> Settings:
    kw.setdefault("public_url", URL)
    kw.setdefault("tokens_path", ledger)
    return Settings(
        api_key=None,
        public_dir=tmp_path / "public",
        daily_usd=20.0,
        daily_reads=200,
        per_token_reads=10,
        per_ip_reads=20,
        model="claude-opus-5-5",
        skill_dir=tmp_path / "no-skill",
        invites={INVITE: "てすと"},
        publish_review=False,
        **kw,
    )


def app(tmp_path, ledger, **kw) -> TestClient:
    return TestClient(create_app(make(tmp_path, ledger, **kw)))


def hdr(code):
    return {"X-Seed-Invite": code} if code else {}


def reg_options(c, code):
    return c.post("/api/passkey/register/options", headers=hdr(code))


def register(c, code, key, **kw):
    r = reg_options(c, code)
    assert r.status_code == 200, r.text
    o = r.json()
    return c.post(
        "/api/passkey/register/verify",
        headers=hdr(code),
        json={"state": o["state"], "credential": key.register(o["options"], **kw)},
    )


def login_options(c):
    r = c.post("/api/passkey/login/options")
    assert r.status_code == 200, r.text
    return r.json()


def login(c, key, **kw):
    o = login_options(c)
    return c.post(
        "/api/passkey/login/verify", json={"state": o["state"], "credential": key.login(o["options"], **kw)}
    )


def claim(c, code):
    return c.post("/api/passkey/claim", json={"code": code})


def enrol(ledger, name="来た人", grants=None, days=7):
    return gate.add(ledger, name, ["enroll"], days, grants=grants)


# ---- 一通り


def test_register_login_claim_and_the_token_works(tmp_path, ledger):
    code = enrol(ledger, "来た人", ["buyer"])
    c = app(tmp_path, ledger)
    assert c.get("/health").json()["passkey"] is True
    key = SoftKey()
    r = register(c, code, key)
    assert r.status_code == 200, r.text
    assert r.json() == {"name": "来た人", "scopes": ["buyer"]}
    r = login(c, key)
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["name"] == "来た人" and got["scopes"] == ["buyer"] and got["seconds"] == 300
    assert re.fullmatch(r"\d{8}", got["code"])
    r = claim(c, f"{got['code'][:4]}-{got['code'][4:]}")  # ハイフンと空白は除いて見る
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["name"] == "来た人" and t["scopes"] == ["buyer"]
    assert t["expires"] == (dt.date.today() + dt.timedelta(days=30)).isoformat()
    assert c.get("/api/whoami", headers=hdr(t["token"])).json() == {"name": "来た人", "scopes": ["buyer"]}
    # 台帳の一件はハッシュだけで、via passkey
    entries = gate.load(ledger)
    minted = [e for e in entries if e.get("via") == "passkey"]
    assert len(minted) == 1 and minted[0]["sha256"] == gate.code_hash(t["token"])
    assert t["token"] not in ledger.read_text()
    # 登録用のコードは使った物になっている
    used = [e for e in entries if "enroll" in e["scope"]]
    assert used[0]["revoked"] and "登録に使った" in used[0]["note"]


def test_days_from_settings(tmp_path, ledger):
    code = enrol(ledger)
    c = app(tmp_path, ledger, passkey_days=3)
    key = SoftKey()
    register(c, code, key)
    t = claim(c, login(c, key).json()["code"]).json()
    assert t["expires"] == (dt.date.today() + dt.timedelta(days=3)).isoformat()
    assert t["scopes"] == ["member"]  # grants の既定


# ---- 登録用のコード


def test_enrol_code_is_single_use(tmp_path, ledger):
    code = enrol(ledger)
    c = app(tmp_path, ledger)
    assert register(c, code, SoftKey()).status_code == 200
    r = reg_options(c, code)
    assert r.status_code == 403 and r.json()["reason"] == "revoked"
    # options を取った後に別の手で使われても、verify で断る
    code2 = enrol(ledger, "二人目")
    o = reg_options(c, code2).json()
    assert register(c, code2, SoftKey()).status_code == 200
    r = c.post(
        "/api/passkey/register/verify",
        headers=hdr(code2),
        json={"state": o["state"], "credential": SoftKey().register(o["options"])},
    )
    assert r.status_code == 403 and r.json()["reason"] == "revoked"


def test_enrol_code_alone_opens_no_other_door(tmp_path, ledger):
    code = enrol(ledger)
    c = app(tmp_path, ledger)
    r = c.post(
        "/api/connect",
        json={"to": "2026-11-06-yoshino-ai-1", "from": "x", "word": "こんにちは", "invite": code},
    )
    assert r.status_code == 403 and r.json()["reason"] == "scope"
    r = c.get("/api/admin/overview", headers=hdr(code))
    assert r.status_code == 403 and r.json()["reason"] == "scope"
    r = c.get("/api/lookup", params={"lat": 34.0, "lon": 134.0, "invite": code})
    assert r.status_code == 403 and r.json()["reason"] == "scope"


def test_other_codes_cannot_register(tmp_path, ledger):
    member = gate.add(ledger, "仲間", ["member"], 90)
    old = gate.add(ledger, "去年", ["enroll"], 1, today=dt.date(2025, 1, 1))
    gone = enrol(ledger, "取り消し")
    gate.revoke(ledger, "取り消し")
    c = app(tmp_path, ledger)
    for code, why in (
        (INVITE, "scope"),  # 招待コードの一覧の物
        (member, "scope"),  # ほかの範囲の token
        ("nope-nope-nope", "unknown"),
        (old, "expired"),
        (gone, "revoked"),
        (None, "missing"),
    ):
        r = reg_options(c, code)
        assert r.status_code == 403, (code, r.text)
        assert r.json()["error"] == "invite_required" and r.json()["reason"] == why
    assert not PK.load(make(tmp_path, ledger).passkey_file)


def test_enrol_refusals_use_register_sentences(tmp_path, ledger):
    member = gate.add(ledger, "仲間", ["member"], 90)
    old = gate.add(ledger, "去年", ["enroll"], 1, today=dt.date(2025, 1, 1))
    used = enrol(ledger, "使った")
    gate.revoke(ledger, "使った")
    c = app(tmp_path, ledger)
    wrong = "登録用のコードが違います。渡された物を、もう一度確かめてください。"
    for code, why, line in (
        (None, "missing", wrong),
        ("nope-nope-nope", "unknown", wrong),
        (old, "expired", "この登録用のコードは期限が切れています。渡した人に、新しい物を頼んでください。"),
        (
            used,
            "revoked",
            "この登録用のコードは、もう使われたか、取り消されています。渡した人に、新しい物を頼んでください。",
        ),
        (INVITE, "scope", "ここに入れるのは、登録用のコードです。招待コードではありません。"),
        (member, "scope", "ここに入れるのは、登録用のコードです。招待コードではありません。"),
    ):
        r = reg_options(c, code)
        assert r.status_code == 403 and r.json()["error"] == "invite_required", why
        assert r.json()["reason"] == why and r.json()["detail"] == [line], why
        assert "招待コードが要る" not in r.text or why == "scope"


def test_wrong_enrol_codes_lead_to_the_block(tmp_path, ledger):
    c = app(tmp_path, ledger, gate_tries=3)
    for n in range(3):
        assert reg_options(c, f"wrong-enrol-{n}").status_code == 403
    code = enrol(ledger)
    assert reg_options(c, code).status_code == 429


def test_block_sentence_on_every_passkey_door(tmp_path, ledger):
    c = app(tmp_path, ledger, gate_tries=3)
    for n in range(3):
        assert reg_options(c, f"wrong-enrol-{n}").status_code == 403
    doors = (
        "/api/passkey/register/options",
        "/api/passkey/register/verify",
        "/api/passkey/login/options",
        "/api/passkey/login/verify",
        "/api/passkey/claim",
    )
    for path in doors:
        r = c.post(path, headers=hdr(enrol(ledger, "x" + str(len(path)))))
        assert r.status_code == 429, path
        assert r.json()["error"] == "too_many_tries" and int(r.headers["Retry-After"]) > 0
        assert re.fullmatch(r"何度も間違えたので、あと \d+ 分ほど受け付けません。", r.json()["detail"]), path
    # 門のほかの口は、招待コードの言い方のまま
    r = c.get("/api/whoami", headers=hdr(INVITE))
    assert r.status_code == 429 and "招待コードを何度も間違えた" in r.json()["detail"]


def test_ledger_rules_for_enrol_and_passkey_tokens(ledger):
    enrol(ledger, "a")
    with pytest.raises(gate.GateError, match="登録用のコードがもうある"):
        enrol(ledger, "a")
    gate.add(ledger, "a", ["member"], 90)  # 手で出した物とは別に見る
    with pytest.raises(gate.GateError, match="もうある"):
        gate.add(ledger, "a", ["member"], 90)
    gate.add(ledger, "a", ["member"], 30, via="passkey")
    gate.add(ledger, "a", ["member"], 30, via="passkey")  # パスキーの物は何本でも
    for args, kw, msg in (
        (["enroll", "member"], {}, "それだけ"),
        (["member"], {"grants": ["member"]}, "grants"),
        (["enroll"], {"grants": ["root"]}, "grants"),
        (["enroll"], {"grants": ["enroll"]}, "grants"),
        (["member"], {"via": "other"}, "via"),
    ):
        with pytest.raises(gate.GateError, match=msg):
            gate.add(ledger, "b", args, 7, **kw)
    rows = gate.rows(ledger)
    assert rows[0]["grants"] == ["member"] and rows[0]["scope"] == ["enroll"]
    assert [r["via"] for r in rows] == ["", "", "passkey", "passkey"]


def test_two_passkey_tokens_for_one_name(tmp_path, ledger):
    gate.add(ledger, "来た人", ["member"], 90)  # 手で出した物
    code = enrol(ledger)
    c = app(tmp_path, ledger)
    key = SoftKey()
    register(c, code, key)
    a = claim(c, login(c, key).json()["code"]).json()["token"]
    b = claim(c, login(c, key).json()["code"]).json()["token"]
    for t in (a, b):
        assert c.get("/api/whoami", headers=hdr(t)).status_code == 200
    with pytest.raises(gate.GateError, match="もうある"):
        gate.add(ledger, "来た人", ["member"], 90)


# ---- 入る


def test_state_is_single_use(tmp_path, ledger):
    code = enrol(ledger)
    c = app(tmp_path, ledger)
    key = SoftKey()
    register(c, code, key)
    o = login_options(c)
    body = {"state": o["state"], "credential": key.login(o["options"])}
    assert c.post("/api/passkey/login/verify", json=body).status_code == 200
    r = c.post("/api/passkey/login/verify", json=body)
    assert r.status_code == 403 and r.json() == {
        "error": "passkey_rejected",
        "reason": "state",
        "detail": [r.json()["detail"][0]],
    }
    # 登録の state で入る事はできない
    code2 = enrol(ledger, "二人目")
    o = reg_options(c, code2).json()
    r = c.post("/api/passkey/login/verify", json={"state": o["state"], "credential": key.login(o["options"])})
    assert r.status_code == 403 and r.json()["reason"] == "state"


def test_register_refuses_wrong_origin_rp_and_missing_uv(tmp_path, ledger):
    c = app(tmp_path, ledger)
    for kw in ({"origin": "http://localhost:9999"}, {"rp_id": "example.org"}, {"uv": False}):
        code = enrol(ledger, f"人 {len(kw)}{next(iter(kw))}")
        r = register(c, code, SoftKey(), **kw)
        assert r.status_code == 403 and r.json()["reason"] == "verify", kw
        # 断られても登録用のコードは生きている
        assert reg_options(c, code).status_code == 200
    assert not PK.load(make(tmp_path, ledger).passkey_file)


def test_login_refuses_wrong_origin_rp_uv_and_backward_counter(tmp_path, ledger):
    code = enrol(ledger)
    c = app(tmp_path, ledger)
    key = SoftKey()
    register(c, code, key)
    for kw in ({"origin": "https://evil.example"}, {"rp_id": "example.org"}, {"uv": False}):
        r = login(c, key, **kw)
        assert r.status_code == 403 and r.json()["error"] == "passkey_rejected", kw
    assert login(c, key, count=5).status_code == 200
    r = login(c, key, count=5)  # 増えていない
    assert r.status_code == 403 and r.json()["reason"] == "verify"
    assert login(c, key, count=3).status_code == 403  # 戻った
    assert login(c, key, count=6).status_code == 200
    # 違う利用者の番号
    assert login(c, key, count=7, user=b"x" * 16).json()["reason"] == "user"


def test_counter_zero_twice_is_accepted(tmp_path, ledger):
    code = enrol(ledger)
    c = app(tmp_path, ledger)
    key = SoftKey()
    register(c, code, key)
    assert login(c, key, count=0).status_code == 200
    assert login(c, key, count=0).status_code == 200


def test_unknown_passkey_and_failed_logins_lead_to_the_block(tmp_path, ledger):
    c = app(tmp_path, ledger, gate_tries=3)
    stranger = SoftKey()
    stranger.user = b"u" * 16
    o = login_options(c)
    r = c.post(
        "/api/passkey/login/verify", json={"state": o["state"], "credential": stranger.login(o["options"])}
    )
    assert r.status_code == 403 and r.json()["reason"] == "unknown"
    for _ in range(2):  # 問いの値の無い答え（state）は数えない（検-059）。数えるのは知らない鍵の方
        o = login_options(c)
        c.post(
            "/api/passkey/login/verify",
            json={"state": o["state"], "credential": stranger.login(o["options"])},
        )
    assert c.post("/api/passkey/login/options").status_code == 429


def test_revoked_passkey_cannot_login_and_its_tokens_stop(tmp_path, ledger, capsys):
    code = enrol(ledger)
    c = app(tmp_path, ledger)
    key = SoftKey()
    register(c, code, key)
    pickup = login(c, key).json()["code"]
    token = claim(c, login(c, key).json()["code"]).json()["token"]
    hand = gate.add(ledger, "来た人", ["member"], 90)  # 手で出した物は残る
    base = ["--folder", str(tmp_path / "seed"), "passkey"]
    pfile = ledger.parent / "passkeys.json"
    assert cli.main([*base, "revoke", "来た人", "--file", str(pfile), "--tokens", str(ledger)]) == 0
    out = capsys.readouterr().out
    assert "（1 件）" in out and out.count("1 件") == 2
    r = login(c, key)
    assert r.status_code == 403 and r.json()["reason"] == "revoked"
    assert c.get("/api/whoami", headers=hdr(token)).json()["reason"] == "revoked"
    assert c.get("/api/whoami", headers=hdr(hand)).status_code == 200
    # 取り消す前に出た受け取りコードでも、もう受け取れない
    r = claim(c, pickup)
    assert r.status_code == 403 and r.json()["error"] == "claim_rejected" and r.json()["reason"] == "revoked"
    # 二度目は何も無い
    assert cli.main([*base, "revoke", "来た人", "--file", str(pfile), "--tokens", str(ledger)]) == 1


# ---- 受け取りコード


def test_pickup_code_single_use_and_expires(tmp_path, ledger):
    code = enrol(ledger)
    client = create_app(make(tmp_path, ledger))
    c = TestClient(client)
    now = [1000.0]
    client.state.passkey_pickups.clock = lambda: now[0]
    key = SoftKey()
    register(c, code, key)
    first = login(c, key).json()["code"]
    assert claim(c, first).status_code == 200
    r = claim(c, first)
    assert r.status_code == 403 and r.json()["error"] == "claim_rejected" and r.json()["reason"] == "unknown"
    late = login(c, key).json()["code"]
    now[0] += 301
    assert claim(c, late).status_code == 403
    soon = login(c, key).json()["code"]
    now[0] += 299
    assert claim(c, soon).status_code == 200


def test_wrong_pickup_codes_lead_to_the_block(tmp_path, ledger):
    code = enrol(ledger)
    c = app(tmp_path, ledger, gate_tries=4)
    key = SoftKey()
    register(c, code, key)
    good = login(c, key).json()["code"]
    for n in range(4):
        assert claim(c, f"{n:08d}" if f"{n:08d}" != good else "99999999").status_code == 403
    r = claim(c, good)
    assert r.status_code == 429 and r.json()["error"] == "too_many_tries"


def test_stores_cap_and_expire():
    now = [0.0]
    s = PK.Pickups(life=10, keep=3, clock=lambda: now[0])
    codes = [s.issue(f"n{i}", ["member"]) for i in range(5)]
    assert len(set(codes)) == 5 and len(s) == 3
    assert s.take(codes[0]) is None and s.take(codes[4])[0] == "n4"
    assert s.take("abc") is None and s.take("1234567") is None
    p = PK.Pending(life=10, clock=lambda: now[0])
    st = p.put(b"c", "login")
    assert p.take(st, "register") is None and p.take(st, "login") is None  # 種類が違えば捨てる
    st = p.put(b"c", "login")
    now[0] = 11
    assert p.take(st, "login") is None


# ---- 置き場と用意


def test_home_server_has_no_passkey_doors(tmp_path, ledger):
    c = app(tmp_path, ledger, home=tmp_path / "home")
    for path in (
        "/api/passkey/register/options",
        "/api/passkey/register/verify",
        "/api/passkey/login/options",
        "/api/passkey/login/verify",
        "/api/passkey/claim",
    ):
        assert c.post(path).status_code == 404, path
    assert c.get("/login").status_code == 404
    assert c.get("/health").json()["passkey"] is False


@pytest.mark.parametrize("kw", [{"public_url": ""}, {"tokens_path": None}])
def test_not_ready_says_so(tmp_path, ledger, kw):
    c = app(tmp_path, ledger, **kw)
    for path in ("/api/passkey/register/options", "/api/passkey/login/options", "/api/passkey/claim"):
        r = c.post(path)
        assert r.status_code == 503 and r.json() == {
            "error": "passkey_unavailable",
            "detail": ["パスキーは準備中です"],
        }
    assert c.get("/health").json()["passkey"] is False
    page = c.get("/login").text
    assert "パスキーは準備中です。" in page and "<script>" not in page


def test_missing_package_says_not_ready(tmp_path, ledger, monkeypatch):
    monkeypatch.setattr(PK, "available", lambda: False)
    c = app(tmp_path, ledger)
    assert c.post("/api/passkey/login/options").status_code == 503
    assert c.get("/health").json()["passkey"] is False


def test_paused_closes_register_and_claim_only(tmp_path, ledger):
    code = enrol(ledger)
    c = app(tmp_path, ledger)
    key = SoftKey()
    register(c, code, key)
    pickup = login(c, key).json()["code"]
    gate.set_paused(gate.pause_path(ledger), True)
    code2 = enrol(ledger, "二人目")
    for r in (
        reg_options(c, code2),
        c.post("/api/passkey/register/verify", headers=hdr(code2)),
        claim(c, pickup),
    ):
        assert r.status_code == 503 and r.json()["reason"] == "paused"
    assert login(c, key).status_code == 200  # 入るのは通す（受け取りで止まる）
    gate.set_paused(gate.pause_path(ledger), False)
    assert claim(c, pickup).status_code == 200  # 止めていた間は使っていない


def test_journal_lines_have_no_secrets(tmp_path, ledger, keyfile):
    log = tmp_path / "audit.log"
    code = enrol(ledger)
    c = app(tmp_path, ledger, audit_path=log)
    key = SoftKey()
    o = reg_options(c, code).json()
    r = c.post(
        "/api/passkey/register/verify",
        headers=hdr(code),
        json={"state": o["state"], "credential": key.register(o["options"])},
    )
    assert r.status_code == 200
    lo = login_options(c)
    got = c.post(
        "/api/passkey/login/verify", json={"state": lo["state"], "credential": key.login(lo["options"])}
    ).json()
    t = claim(c, got["code"]).json()
    claim(c, "00000000" if got["code"] != "00000000" else "11111111")
    recs = [json.loads(ln) for ln in log.read_text().splitlines()]
    assert [(r["actor"], r["action"], r["detail"]) for r in recs] == [
        ("来た人", "passkey.register", "通した"),
        ("来た人", "passkey.login", "通した"),
        ("来た人", "passkey.claim", "通した"),
        ("?", "passkey.claim", "断った: unknown"),
    ]
    text = log.read_text()
    for secret in (
        code,
        got["code"],
        t["token"],
        o["state"],
        lo["state"],
        o["options"]["challenge"],
        lo["options"]["challenge"],
        b64u(key.cred_id),
    ):
        assert secret not in text


def test_passkey_file_holds_no_secrets_and_is_600(tmp_path, ledger):
    code = enrol(ledger)
    c = app(tmp_path, ledger)
    key = SoftKey()
    o = reg_options(c, code).json()
    c.post(
        "/api/passkey/register/verify",
        headers=hdr(code),
        json={"state": o["state"], "credential": key.register(o["options"])},
    )
    pfile = ledger.parent / "passkeys.json"
    assert oct(pfile.stat().st_mode & 0o777) == "0o600"
    (k,) = json.loads(pfile.read_text())["passkeys"]
    assert set(k) <= {
        "name",
        "scope",
        "id",
        "public_key",
        "sign_count",
        "user",
        "created",
        "last_used",
        "revoked",
        "transports",
    }
    assert k["id"] == b64u(key.cred_id) and k["user"] == o["options"]["user"]["id"]
    text = pfile.read_text()
    assert code not in text and o["options"]["challenge"] not in text and o["state"] not in text
    # 一覧には公開の鍵を出さない
    (row,) = PK.rows(pfile)
    assert "public_key" not in row and "user" not in row and len(row["id"]) == 8
    # 置かない欄がある物は読まない
    pfile.write_text(json.dumps({"passkeys": [{**k, "private_key": "x"}]}))
    with pytest.raises(PK.PasskeyError):
        PK.load(pfile)


def test_passkey_file_from_env(tmp_path, monkeypatch, ledger):
    monkeypatch.setenv("SEED_TOKENS", str(ledger))
    monkeypatch.setenv("SEED_PASSKEYS", str(tmp_path / "pk.json"))
    monkeypatch.setenv("SEED_PASSKEY_DAYS", "12")
    s = Settings.from_env()
    assert s.passkey_file == tmp_path / "pk.json" and s.passkey_days == 12
    monkeypatch.delenv("SEED_PASSKEYS")
    assert Settings.from_env().passkey_file == ledger.parent / "passkeys.json"


def test_site_names():
    assert PK.site("https://seed.aiseed.dev") == ("seed.aiseed.dev", "https://seed.aiseed.dev")
    assert PK.site("https://seed.aiseed.dev/") == ("seed.aiseed.dev", "https://seed.aiseed.dev")
    assert PK.site("http://localhost:8010") == ("localhost", "http://localhost:8010")
    assert PK.site("") is None and PK.site("seed.aiseed.dev") is None


@pytest.mark.parametrize(
    ("url", "want"),
    [
        ("https://seed.aiseed.dev", ("seed.aiseed.dev", "https://seed.aiseed.dev")),
        ("https://seed.aiseed.dev:8443", ("seed.aiseed.dev", "https://seed.aiseed.dev:8443")),
        ("http://localhost", ("localhost", "http://localhost")),
        ("http://localhost:8010", ("localhost", "http://localhost:8010")),
        ("http://seed.aiseed.dev", None),
        ("http://example.org:8010", None),
        ("http://127.0.0.1:8010", None),
        ("https://192.168.0.5", None),
        ("https://192.168.0.5:8443", None),
        ("https://[::1]", None),
        ("https://[2001:db8::1]:8443", None),
        ("http://[::1]:8010", None),
        ("ftp://localhost", None),
    ],
)
def test_site_refuses_what_a_browser_refuses(url, want):
    assert PK.site(url) == want


def test_pending_cap_per_owner():
    now = [0.0]
    p = PK.Pending(life=100, clock=lambda: now[0])
    other = p.put(b"o", "login", None, "10.0.0.2")
    mine = [p.put(bytes([i]), "login", None, "10.0.0.1") for i in range(PK.OWNER_KEEP + 1)]
    assert len(p) == PK.OWNER_KEEP + 1  # 持ち主 20 + ほかの人 1
    assert p.take(mine[0], "login") is None  # 21 個目で、自分の一番古い物が落ちた
    assert p.take(mine[1], "login") == (bytes([1]), {})
    assert p.take(mine[-1], "login") is not None
    assert p.take(other, "login") == (b"o", {})  # ほかの人の物は残る
    # 持ち主を渡さない物は数えない
    free = [p.put(b"f", "login") for _ in range(PK.OWNER_KEEP + 5)]
    assert all(p.take(f, "login") is not None for f in free)
    # 命の切れた物は数えない
    q = PK.Pending(life=10, clock=lambda: now[0])
    first = [q.put(b"a", "login", None, "x") for _ in range(PK.OWNER_KEEP)]
    now[0] = 11
    fresh = q.put(b"b", "login", None, "x")
    assert q.take(first[0], "login") is None and q.take(fresh, "login") is not None


def test_passkey_module_imports_nothing_from_seed():
    src = Path(PK.__file__).read_text(encoding="utf-8")
    assert not re.search(r"^\s*(from|import)\s+(seed|\.)", src, re.MULTILINE)


# ---- 頁


def test_login_page_is_written_and_self_contained(tmp_path, ledger):
    s = make(tmp_path, ledger)
    site = pages.write_site(s)
    for p in (site / "login.html", site / "login" / "index.html"):
        page = p.read_text(encoding="utf-8")
        assert "パスキーで入る" in page and "初めての時" in page and "登録用のコード" in page
        assert "<script>" in page and not re.search(r"<script[^>]*\bsrc=", page)
        # 外から読む物（script、画像、style、font）は無い。頭と足の行き先の link（GitHub など）は読む物ではない
        assert (
            not re.search(r"""(src|srcset)=["']?https?:""", page)
            and "<link" not in page
            and "@import" not in page
        )
        assert "/api/passkey/login/verify" in page and "/api/passkey/register/verify" in page
        # 外の場所へは何も取りに行かない（fetch は同じオリジンの道だけ）
        for m in re.findall(r"fetch\(([^,)]+)", page):
            assert m.strip() == "path"
        for word in ("WebAuthn", "token", "RP", "電話", "localStorage", "sessionStorage"):
            assert word not in page.split("<script>")[0], word
        assert "localStorage" not in page and "sessionStorage" not in page and "location.search" not in page
    # 入口の頭に「入る」
    assert 'href="/login"' in (site / "index.html").read_text(encoding="utf-8")
    c = TestClient(create_app(s))
    r = c.get("/login")
    assert r.status_code == 200 and "パスキーで入る" in r.text
    assert r.headers["content-security-policy"].startswith("default-src 'none'")


def test_login_page_link_only_when_ready(tmp_path, ledger):
    site = pages.write_site(make(tmp_path, ledger, public_url=""))
    assert 'href="/login"' not in (site / "index.html").read_text(encoding="utf-8")
    assert "パスキーは準備中です。" in (site / "login.html").read_text(encoding="utf-8")


def test_page_has_no_outside_urls(tmp_path, ledger):
    page = pages.login_html(True)
    body = page.split("<main>")[1].split("</main>")[0]
    assert not re.search(r"https?://", body)


# ---- 命令


def test_cli_enrol_and_passkey_list(tmp_path, ledger, capsys, monkeypatch):
    monkeypatch.delenv("SEED_PASSKEYS", raising=False)
    base = ["--folder", str(tmp_path / "seed")]
    assert (
        cli.main(
            [*base, "token", "add", "来た人", "--scope", "enroll", "--grants", "buyer", "--file", str(ledger)]
        )
        == 0
    )
    out = capsys.readouterr()
    code = out.out.strip()
    assert len(code) >= 24 and "\n" not in code
    assert "/login" in out.err and code not in out.err
    (e,) = gate.load(ledger)
    assert e["scope"] == ["enroll"] and e["grants"] == ["buyer"]
    assert e["expires"] == (dt.date.today() + dt.timedelta(days=7)).isoformat()
    assert cli.main([*base, "token", "add", "x", "--grants", "buyer", "--file", str(ledger)]) == 1
    capsys.readouterr()
    # 登録して受け取る
    c = app(tmp_path, ledger)
    key = SoftKey()
    assert register(c, code, key).status_code == 200
    claim(c, login(c, key).json()["code"])
    assert cli.main([*base, "token", "list", "--file", str(ledger)]) == 0
    listed = capsys.readouterr().out
    assert "enroll → buyer" in listed and "パスキーで出した" in listed
    # passkey list は台帳の隣を既定に読む（--file か SEED_PASSKEYS が無ければ SEED_TOKENS の隣）
    monkeypatch.setenv("SEED_TOKENS", str(ledger))
    assert cli.main([*base, "passkey", "list"]) == 0
    listed = capsys.readouterr().out
    assert "来た人" in listed and "buyer" in listed and "生きている" in listed
    k = json.loads((ledger.parent / "passkeys.json").read_text())["passkeys"][0]
    assert k["public_key"] not in listed and k["id"] not in listed
    assert cli.main([*base, "passkey", "revoke", "来た人"]) == 0
    assert "取り消した" in capsys.readouterr().out
    assert cli.main([*base, "passkey", "list"]) == 0
    assert "取り消した" in capsys.readouterr().out
