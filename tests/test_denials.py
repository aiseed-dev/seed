# SPDX-License-Identifier: AGPL-3.0-or-later
"""断った行の数を抑える（limits.Denials と gate.Journal.deny）、記録の状態の戻り、管理の token の記録の順。"""

import datetime as dt
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kagi import audit
from seed import lookup as L
from seed.server import gate
from seed.server.limits import (
    DENY_MISSING,
    DENY_OVERFLOW,
    DENY_SUMMARY,
    Denials,
    Tries,
    denied_count,
    net_of,
)
from seed.server.main import create_app
from seed.server.settings import Settings

INVITE = "inv-test-code-1234"


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def summary(n: int, ip: str, reason: str = "unknown", actor: str = "?") -> tuple[str, str]:
    """試しか名のある物のまとめの行（呼び名、文）。"""
    return actor, f"断った: {reason} ほか {n} 回（{ip} から 1 分に。一行にまとめた）"


def missing(n: int, k: int) -> tuple[str, str]:
    """コード無しのまとめの行。"""
    return "?", f"断った: missing ほか {n} 回（{k} の番地から 1 分に。一行にまとめた）"


def overflow(cap: int, n: int) -> tuple[str, str]:
    return "?", DENY_OVERFLOW.format(m=1, cap=cap, n=n)


# ---- 番地を揃える


def test_net_of():
    assert net_of("192.0.2.7") == "192.0.2.7"
    assert net_of("2001:db8:1:2:aaaa::1") == "2001:db8:1:2::/64"
    assert net_of("2001:db8:1:2:ffff:ffff:ffff:ffff") == "2001:db8:1:2::/64"
    assert net_of("2001:db8::1") == "2001:db8::/64"
    assert net_of("::ffff:192.0.2.7") == "192.0.2.7"  # IPv4 を IPv6 の形で書いた物は IPv4 に
    assert net_of("testclient") == "testclient" and net_of("") == ""


def test_tries_share_a_count_within_one_64():
    t = Tries(tries=3, window=60, block=60, clock=lambda: 0.0)
    assert t.fail("2001:db8:1:2::1") is False
    assert t.fail("2001:db8:1:2::2") is False
    assert t.fail("2001:db8:1:3::1") is False  # 別の /64 は別に数える
    assert t.fail("2001:db8:1:2:dead::9") is True
    assert t.blocked("2001:db8:1:2::abcd") > 0
    assert t.blocked("2001:db8:1:3::1") == 0


def test_denials_share_a_key_within_one_64():
    clk = Clock()
    d = Denials(clock=clk)
    assert d.take("2001:db8:1:2::1", "?", "unknown")[1] is True
    assert d.take("2001:db8:1:2::2", "?", "unknown")[1] is False
    assert d.take("2001:db8:1:3::1", "?", "unknown")[1] is True
    clk.t = 60
    assert d.flush() == [summary(1, "2001:db8:1:2::/64")]


# ---- Denials


def test_summary_texts_are_the_agreed_ones():
    assert DENY_SUMMARY.format(reason="scope", n=3, ip="10.0.0.7", m=1) == (
        "断った: scope ほか 3 回（10.0.0.7 から 1 分に。一行にまとめた）"
    )
    assert DENY_MISSING.format(n=4999, k=5000, m=1) == (
        "断った: missing ほか 4999 回（5000 の番地から 1 分に。一行にまとめた）"
    )
    assert DENY_OVERFLOW.format(m=1, cap=60, n=7) == (
        "断った: 行が多いので 1 分に 60 行で止めた（書かなかった 7 件）"
    )


def test_missing_is_one_key_for_all_addresses():
    clk = Clock()
    d = Denials(clock=clk)
    assert d.take("10.0.0.1", "?", "missing") == ([], True)
    assert [d.take(f"10.0.0.{i}", "?", "missing")[1] for i in range(1, 6)] == [False] * 5
    assert d.pending() == 5
    clk.t = 59.9
    assert d.flush() == []
    clk.t = 60
    assert d.flush() == [missing(5, 5)]  # 10.0.0.1 から 10.0.0.5 の五つ
    assert d.pending() == 0
    assert d.take("10.0.0.1", "?", "missing") == ([], True)  # 次の window はまた一行


def test_missing_counts_addresses_up_to_keep():
    clk = Clock()
    d = Denials(keep=10, clock=clk)
    for i in range(50):
        d.take(f"10.0.1.{i}", "?", "missing")
    clk.t = 60
    assert d.flush() == [missing(49, 10)]


def test_guesses_keyed_by_address_and_reason():
    clk = Clock()
    d = Denials(clock=clk)
    assert d.take("a", "?", "unknown")[1] is True
    assert d.take("a", "?", "expired")[1] is True
    assert d.take("a", "?", "unknown")[1] is False
    assert d.take("b", "?", "unknown")[1] is True
    assert d.take("a", "?", "missing")[1] is True  # コード無しは別の組
    clk.t = 60
    assert d.flush() == [summary(1, "a")]
    assert d.take("a", "?", "unknown")[1] is True


def test_named_keyed_by_name_and_reason_not_address():
    clk = Clock()
    d = Denials(clock=clk)
    assert d.take("a", "仲間", "scope")[1] is True
    assert d.take("b", "仲間", "scope")[1] is False  # 番地を替えても同じ組
    assert d.take("a", "仲間", "limit")[1] is True
    assert d.take("a", "買い手", "scope")[1] is True
    for _ in range(3):
        d.take("a", "買い手", "scope")
    clk.t = 60
    assert d.flush() == [
        summary(1, "a ほか", "scope", "仲間"),  # 初めの番地と、ほかの番地からも
        summary(3, "a", "scope", "買い手"),
    ]


def test_named_reason_empty_has_one_space():
    clk = Clock()
    d = Denials(clock=clk)
    d.take("a", "仲間", "")
    d.take("a", "仲間", "")
    clk.t = 60
    assert d.flush() == [("仲間", "断った: ほか 1 回（a から 1 分に。一行にまとめた）")]


def test_no_summary_when_only_one_denial():
    clk = Clock()
    d = Denials(clock=clk)
    d.take("a", "?", "missing")
    d.take("a", "?", "unknown")
    d.take("a", "仲間", "scope")
    clk.t = 61
    assert d.flush() == []


def test_guess_cap_and_overflow_line():
    clk = Clock()
    d = Denials(lines=5, clock=clk)
    writes = [d.take(f"10.0.0.{i}", "?", "unknown")[1] for i in range(8)]
    assert writes == [True] * 5 + [False] * 3
    assert d.pending() == 3
    clk.t = 60
    assert d.flush()[0] == overflow(5, 3)
    assert d.pending() == 0


def test_guess_summaries_beyond_the_cap_become_part_of_the_overflow():
    clk = Clock()
    d = Denials(lines=2, clock=clk)
    for ip in ("a", "b"):
        d.take(ip, "?", "unknown")
        d.take(ip, "?", "unknown")
    clk.t = 60
    assert d.flush() == [summary(1, "a"), summary(1, "b")]  # 新しい分の二行は、二つのまとめで使う
    clk.t = 61
    d.take("c", "?", "unknown")  # 空きが無いので書かない
    assert d.pending() == 1
    clk.t = 121
    assert d.flush() == [overflow(2, 1)]


def test_the_cap_does_not_touch_missing_or_named():
    clk = Clock()
    d = Denials(lines=2, clock=clk)
    for i in range(10):
        d.take(f"10.0.0.{i}", "?", "unknown")
    assert d.take("x", "?", "missing")[1] is True
    assert d.take("x", "仲間", "scope")[1] is True


def test_keep_bounds_the_keys():
    clk = Clock()
    d = Denials(keep=3, clock=clk)
    out = []
    for i in range(10):
        out += d.take("a", f"人{i}", "scope")[0]
        out += d.take("a", f"人{i}", "scope")[0]
        out += d.take(f"g{i}", "?", "unknown")[0]
        out += d.take(f"g{i}", "?", "unknown")[0]
    assert len(d._named) == 3 and len(d._guess) == 3 and d.pending() == 6
    assert [x for x in out if x[0] != "?"] == [summary(1, "a", "scope", f"人{i}") for i in range(7)]
    assert [x for x in out if x[0] == "?"] == [summary(1, f"g{i}") for i in range(7)]


def test_denied_count():
    assert denied_count("断った: missing") == 1
    assert denied_count(summary(12, "10.0.0.1")[1]) == 12
    assert denied_count(summary(5, "2001:db8::/64 ほか", "scope", "仲間")[1]) == 5
    assert denied_count(missing(4999, 5000)[1]) == 4999
    assert denied_count("断った: ほか 4 回（a から 1 分に。一行にまとめた）") == 4
    assert denied_count(DENY_OVERFLOW.format(m=1, cap=60, n=40)) == 40
    assert denied_count("通した") == 0
    # まとめの行でない行（した事が gate でない）は、まとめの形の文でも 1
    assert denied_count(missing(4999, 5000)[1], summed=False) == 1


# ---- 門と記録


@pytest.fixture(autouse=True)
def no_lookup(monkeypatch):
    monkeypatch.setattr(L, "_load", lambda: None)
    L.clear_cache()
    yield
    L.clear_cache()


@pytest.fixture
def ledger(tmp_path) -> Path:
    return tmp_path / "etc" / "tokens.json"


@pytest.fixture
def keyfile(tmp_path, monkeypatch) -> Path:
    k = tmp_path / "log-key"
    k.write_bytes(b"denials-test-key-not-a-secret-0")
    os.chmod(k, 0o600)
    monkeypatch.setenv("KAGI_LOG_KEY_FILE", str(k))
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    return k


def make(tmp_path, ledger, audit_path) -> Settings:
    return Settings(
        api_key="test-key",
        public_dir=tmp_path / "public",
        daily_usd=20.0,
        daily_reads=200,
        per_token_reads=10,
        per_ip_reads=20,
        model="claude-opus-5-5",
        skill_dir=tmp_path / "no-skill",
        invites={INVITE: "てすと"},
        open=False,
        tokens_path=ledger,
        audit_path=audit_path,
        publish_review=False,
    )


def connect(c, code):
    return c.post(
        "/api/connect", json={"to": "2026-11-06-yoshino-ai-1", "from": "x", "word": "w", "invite": code}
    )


def lines(log):
    return [json.loads(x) for x in log.read_text("utf-8").splitlines() if x.strip()]


def test_300_requests_without_a_code_give_few_lines(tmp_path, ledger, keyfile):
    log = tmp_path / "audit" / "audit.log"
    c = TestClient(create_app(make(tmp_path, ledger, log)))
    j = c.app.state.settings.journal
    clk = Clock()
    j.denials = Denials(clock=clk)
    for _ in range(300):
        r = connect(c, None)
        assert (
            r.status_code == 403 and r.json()["reason"] == "missing"
        )  # missing は間違えた数に数えない（429 にならない）
    assert len(lines(log)) == 1
    assert j.denied_today() == 300  # まだ書いていない分も足す
    clk.t = 61
    # 何かを書く時に、まとめを先に書く
    assert c.get("/api/lookup", params={"lat": 34.0, "lon": 134.0, "invite": INVITE}).status_code == 200
    got = [(r["actor"], r["action"], r["detail"]) for r in lines(log)]
    assert got == [
        ("?", "connect", "断った: missing 2026-11-06-yoshino-ai-1"),
        ("?", "gate", missing(299, 1)[1]),
        ("てすと", "lookup", "通した"),
    ]
    assert j.denied_today() == 300
    assert audit.verify(log, audit.find_key())[1] == []


def test_known_token_out_of_scope_keeps_its_name_in_both_lines(tmp_path, ledger, keyfile):
    member = gate.add(ledger, "仲間", ["member"], 90)
    log = tmp_path / "audit" / "audit.log"
    c = TestClient(create_app(make(tmp_path, ledger, log)))
    j = c.app.state.settings.journal
    clk = Clock()
    j.denials = Denials(clock=clk)
    for _ in range(5):
        r = c.get("/api/admin/overview", headers=hdr(member))
        assert r.status_code == 403 and r.json()["reason"] == "scope"
    assert j.denied_today() == 5
    clk.t = 61
    assert c.get("/api/lookup", params={"lat": 34.0, "lon": 134.0, "invite": INVITE}).status_code == 200
    got = [(r["actor"], r["action"], r["detail"]) for r in lines(log)]
    assert got == [
        ("仲間", "admin.overview", "断った: scope"),
        ("仲間", "gate", "断った: scope ほか 4 回（testclient から 1 分に。一行にまとめた）"),
        ("てすと", "lookup", "通した"),
    ]
    assert j.denied_today() == 5
    assert member not in log.read_text()


def test_wrong_code_after_missing_gets_its_own_line(tmp_path, ledger, keyfile):
    log = tmp_path / "audit" / "audit.log"
    c = TestClient(create_app(make(tmp_path, ledger, log)))
    j = c.app.state.settings.journal
    clk = Clock()
    j.denials = Denials(clock=clk)
    for _ in range(3):
        connect(c, None)
    for _ in range(2):
        connect(c, "wrong-code-zzzz")
    rid = "2026-11-06-yoshino-ai-1"
    got = [(r["actor"], r["action"], r["detail"]) for r in lines(log)]
    assert got == [("?", "connect", f"断った: missing {rid}"), ("?", "connect", f"断った: unknown {rid}")]
    assert j.denied_today() == 5
    clk.t = 61
    j.record("人", "x", "通した")
    got = [(r["actor"], r["detail"]) for r in lines(log)][2:]
    assert got == [
        missing(2, 1),
        summary(1, "testclient", "unknown"),
        ("人", "通した"),
    ]
    assert j.denied_today() == 5
    assert "wrong-code-zzzz" not in log.read_text()


def test_register_with_a_non_enroll_token_names_the_holder(tmp_path, ledger, keyfile):
    member = gate.add(ledger, "仲間", ["member"], 90)
    log = tmp_path / "audit" / "audit.log"
    s = replace(make(tmp_path, ledger, log), public_url="https://seed.example")
    c = TestClient(create_app(s))
    if not s.passkey_ready():
        pytest.skip("パスキーの用意が無い（webauthn か SEED_PUBLIC_URL）")
    r = c.post("/api/passkey/register/options", headers=hdr(member))
    assert r.status_code == 403 and r.json()["reason"] == "scope"
    r = c.post("/api/passkey/register/options", headers=hdr("nope-nope-nope"))
    assert r.json()["reason"] == "unknown"
    got = [(x["actor"], x["action"], x["detail"]) for x in lines(log)]
    assert got == [
        ("仲間", "passkey.register", "断った: scope"),
        ("?", "passkey.register", "断った: unknown"),
    ]


def test_overflow_line_counts_in_denied_today(tmp_path, ledger, keyfile):
    log = tmp_path / "audit.log"
    j = gate.Journal(log)
    clk = Clock()
    j.denials = Denials(lines=3, clock=clk)
    for i in range(10):
        j.deny(f"10.0.0.{i}", "?", "connect", "断った: unknown")
    assert len(lines(log)) == 3 and j.denied_today() == 10
    clk.t = 60
    j.record("人", "connect", "通した")
    details = [r["detail"] for r in lines(log)]
    assert details[3] == DENY_OVERFLOW.format(m=1, cap=3, n=7) and details[4] == "通した"
    assert j.denied_today() == 10
    assert j.denied_today(dt.date.today() - dt.timedelta(days=1)) == 0


def _addr(i: int) -> str:
    return f"10.{i // 65536}.{i // 256 % 256}.{i % 256}"


def test_a_flood_without_codes_does_not_hide_other_denials(tmp_path, keyfile):
    """検査の場面: 1 分に 5000 の番地から 5000 回のコード無し。その間の名のある断りと、違うコードの断りは行に残る。"""
    log = tmp_path / "audit.log"
    j = gate.Journal(log)
    clk = Clock()
    j.denials = Denials(clock=clk)
    for i in range(5000):
        j.deny(_addr(i), "?", "connect", "断った: missing")
        if i == 2500:
            j.deny("192.0.2.9", "kaite", "admin.overview", "断った: scope")
            j.deny("192.0.2.10", "?", "connect", "断った: unknown")
    got = [(r["actor"], r["action"], r["detail"]) for r in lines(log)]
    assert got == [
        ("?", "connect", "断った: missing"),
        ("kaite", "admin.overview", "断った: scope"),
        ("?", "connect", "断った: unknown"),
    ]
    assert j.denied_today() == 5002
    clk.t = 60
    j.record("人", "x", "通した")
    tail = [(r["actor"], r["detail"]) for r in lines(log)][3:]
    assert tail == [missing(4999, 5000), ("人", "通した")]
    assert not any("行が多い" in r["detail"] for r in lines(log))
    assert j.denied_today() == 5002
    assert audit.verify(log, audit.find_key())[1] == []


def test_guess_cap_does_not_hide_a_named_denial(tmp_path, keyfile):
    log = tmp_path / "audit.log"
    j = gate.Journal(log)
    clk = Clock()
    j.denials = Denials(clock=clk)
    for i in range(200):
        j.deny(_addr(i), "?", "connect", "断った: unknown")
        if i == 150:
            j.deny("192.0.2.9", "kaite", "admin.overview", "断った: scope")
    got = [(r["actor"], r["detail"]) for r in lines(log)]
    assert len(got) == 61
    assert ("kaite", "断った: scope") in got
    assert got.count(("?", "断った: unknown")) == 60
    assert j.denied_today() == 201
    clk.t = 60
    j.record("人", "x", "通した")
    after = [(r["actor"], r["detail"]) for r in lines(log)][61:]
    assert after == [overflow(60, 140), ("人", "通した")]
    assert j.denied_today() == 201


def test_lock_fallback_warns_once(tmp_path, monkeypatch, caplog):
    import logging

    from seed.server import passkey as PK

    def no_open(*a, **kw):
        raise PermissionError("no")

    for mod, path in ((gate, tmp_path / "t" / "tokens.json"), (PK, tmp_path / "p" / "passkeys.json")):
        monkeypatch.setattr(mod.os, "open", no_open)
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            for _ in range(3):
                with mod._locked(path):
                    pass
        monkeypatch.undo()
        warns = [r for r in caplog.records if "process をまたぐ鍵は効いていない" in r.getMessage()]
        assert len(warns) == 1, mod
        assert str(path.parent) in warns[0].getMessage() and "PermissionError" in warns[0].getMessage()


def test_journal_state_recovers_after_a_good_write(tmp_path, keyfile):
    log = tmp_path / "audit.log"
    log.write_text("これは記録の行ではない\n")
    j = gate.Journal(log)
    j.record("人", "x", "通した")
    assert j.state == "error"
    log.unlink()
    j.record("人", "x", "通した")
    assert j.state == "on"


def test_tail_reads_the_end_newest_first(tmp_path, keyfile):
    log = tmp_path / "audit.log"
    j = gate.Journal(log)
    for i in range(300):
        j.record("人", "x", f"行 {i}")
    got = j.tail(3)
    assert [x["detail"] for x in got] == ["行 299", "行 298", "行 297"]
    assert set(got[0]) == {"seq", "ts", "actor", "action", "detail"}
    assert len(j.tail(1000)) == 300
    assert gate.Journal(tmp_path / "none.log").tail() == []


# ---- 管理の口の token の記録（した後に一行）と期限の上限


def hdr(code):
    return {"X-Seed-Invite": code}


def test_admin_token_lines_come_after_the_result(tmp_path, ledger, keyfile):
    admin = gate.add(ledger, "動かす人", ["admin"], 90)
    log = tmp_path / "audit" / "audit.log"
    c = TestClient(create_app(make(tmp_path, ledger, log)))
    clk = Clock()
    c.app.state.settings.journal.denials = Denials(clock=clk)
    assert (
        c.post(
            "/api/admin/tokens", json={"name": "買い手", "scope": "buyer", "days": 14}, headers=hdr(admin)
        ).status_code
        == 200
    )
    r = c.post("/api/admin/tokens", json={"name": "買い手", "scope": "buyer"}, headers=hdr(admin))
    assert r.status_code == 400  # 同じ呼び名
    clk.t = 61
    assert c.post("/api/admin/tokens/revoke", json={"name": "買い手"}, headers=hdr(admin)).json() == {
        "revoked": 1
    }
    assert c.post("/api/admin/tokens/revoke", json={"name": "買い手"}, headers=hdr(admin)).status_code == 400
    got = [
        (r["actor"], r["action"], r["detail"]) for r in lines(log) if r["action"].startswith("admin.token")
    ]
    assert got == [
        ("動かす人", "admin.token.add", "通した 買い手 buyer"),
        ("動かす人", "admin.token.add", "断った: token_rejected 買い手 buyer"),
        ("動かす人", "admin.token.revoke", "通した 買い手"),
        ("動かす人", "admin.token.revoke", "断った: token_rejected 買い手"),
    ]


@pytest.mark.parametrize("days", [0, -1, 366, 3650])
def test_admin_token_days_cap(tmp_path, ledger, days):
    admin = gate.add(ledger, "動かす人", ["admin"], 90)
    c = TestClient(create_app(make(tmp_path, ledger, None)))
    r = c.post("/api/admin/tokens", json={"name": "x", "scope": "member", "days": days}, headers=hdr(admin))
    assert r.status_code == 400 and r.json()["error"] == "token_rejected"
    assert [t["name"] for t in gate.rows(ledger)] == ["動かす人"]
    r = c.post("/api/admin/tokens", json={"name": "x", "scope": "member", "days": 365}, headers=hdr(admin))
    assert r.status_code == 200
    # 命令（seed token）は今まで通り gate.MAX_DAYS まで
    gate.add(ledger, "長い人", ["member"], gate.MAX_DAYS)
