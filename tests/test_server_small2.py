# SPDX-License-Identifier: AGPL-3.0-or-later
"""サーバーの小さい直し（二回目）。

- 検-034 の続き: 期限の切れた token、取り消した token の断りも、台帳の行の呼び名で書く。
- 検-015、検-033: 全部の答えに X-Content-Type-Options: nosniff。
- 検-044 W-3: os.chown の無い所（Windows）でも台帳を書き直せる。
- 検-044 W-4: 公開のファイルは、Windows でも改行が \\n のまま。
"""

import datetime as dt
import json
import os
import pathlib

import pytest
from fastapi.testclient import TestClient

from seed import lookup as L
from seed.records import Line, Public
from seed.server import gate
from seed.server import publish as P
from seed.server.main import create_app
from seed.server.settings import Settings

INVITE = "inv-test-code-1234"
TOKEN = "t" * 32
RID = "2026-11-06-yoshino-ai-1"


@pytest.fixture(autouse=True)
def no_lookup(monkeypatch):
    monkeypatch.setattr(L, "_load", lambda: None)
    L.clear_cache()
    yield
    L.clear_cache()


@pytest.fixture
def keyfile(tmp_path, monkeypatch):
    k = tmp_path / "log-key"
    k.write_bytes(b"small2-test-key-not-a-secret-00")
    os.chmod(k, 0o600)
    monkeypatch.setenv("KAGI_LOG_KEY_FILE", str(k))
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    return k


def make(tmp_path, **kw) -> Settings:
    kw.setdefault("publish_review", False)
    return Settings(
        api_key=None,
        public_dir=tmp_path / "public",
        daily_usd=1.0,
        daily_reads=10,
        per_token_reads=10,
        per_ip_reads=10,
        model="m",
        skill_dir=tmp_path / "no-skill",
        invites={INVITE: "てすと"},
        open=False,
        tokens_path=tmp_path / "etc" / "tokens.json",
        audit_path=tmp_path / "audit" / "audit.log",
        **kw,
    )


def hdr(code):
    return {"X-Seed-Invite": code} if code else {}


def lines_of(st: Settings) -> list[tuple[str, str, str]]:
    out = []
    for ln in st.audit_path.read_text("utf-8").splitlines():
        r = json.loads(ln)
        out.append((r["actor"], r["action"], r["detail"]))
    return out


# ---- 検-034 の続き


def test_expired_and_revoked_tokens_are_denied_under_their_name(tmp_path, keyfile):
    st = make(tmp_path)
    old = gate.add(st.tokens_path, "古い人", ["member"], 1, today=dt.date(2020, 1, 1))
    gone = gate.add(st.tokens_path, "取り消した人", ["admin"], 90)
    gate.revoke(st.tokens_path, "取り消した人")
    c = TestClient(create_app(st))
    r = c.get("/api/admin/overview", headers=hdr(old))
    assert r.status_code == 403 and r.json()["reason"] == "expired"
    r = c.get("/api/admin/overview", headers=hdr(gone))
    assert r.status_code == 403 and r.json()["reason"] == "revoked"
    assert c.get("/api/admin/overview", headers=hdr("x" * 24)).json()["reason"] == "unknown"
    got = lines_of(st)
    assert ("古い人", "admin.overview", "断った: expired") in got
    assert ("取り消した人", "admin.overview", "断った: revoked") in got
    assert ("?", "admin.overview", "断った: unknown") in got
    text = st.audit_path.read_text("utf-8")
    assert old not in text and gone not in text
    # 間違えた回数には今まで通り数える（expired と revoked は数える理由）
    assert st.tries._fails


def test_named_denials_go_to_the_named_group(tmp_path, keyfile):
    """呼び名が付けば、Denials の「呼び名の分かる断り」の組（番地を替えても同じ組）。"""
    st = make(tmp_path)
    old = gate.add(st.tokens_path, "古い人", ["member"], 1, today=dt.date(2020, 1, 1))
    c = TestClient(create_app(st))
    for _ in range(3):
        c.get("/api/admin/overview", headers=hdr(old))
    named = [x for x in lines_of(st) if x[0] == "古い人"]
    assert named == [("古い人", "admin.overview", "断った: expired")]  # 二回目からはまとめる
    assert st.journal.denials.pending() == 2


# ---- nosniff


def test_every_answer_says_nosniff(tmp_path):
    st = make(tmp_path)
    c = TestClient(create_app(st))
    answers = [
        c.get("/health"),
        c.get("/"),
        c.head("/"),
        c.get("/manual"),
        c.get("/static/field.jpg"),
        c.get("/static/.x"),
        c.get("/robots.txt"),
        c.get("/index.json"),
        c.get("/p/nothing-here"),
        c.get("/public/x.md"),
        c.get("/no/such/path"),
        c.get("/api/admin/overview"),
        c.post("/api/publish", content=b"{}"),
        c.post("/api/connect", json={}),
        c.get("/login"),
    ]
    assert {r.status_code for r in answers} >= {200, 403, 404, 422}
    for r in answers:
        assert r.headers.get("x-content-type-options") == "nosniff", (r.request.url, r.status_code)
    assert c.get("/").headers["content-security-policy"]  # CSP はそのまま


# ---- 検-044 W-3


def test_ledger_rewrites_without_chown(tmp_path, monkeypatch):
    ledger = tmp_path / "etc" / "tokens.json"
    gate.add(ledger, "a", ["member"], 30)
    monkeypatch.delattr(os, "chown")  # Windows の os には chown が無い
    gate.add(ledger, "b", ["member"], 30)
    assert [r["name"] for r in gate.rows(ledger)] == ["a", "b"]
    assert not list(ledger.parent.glob("*.tmp"))


# ---- 検-044 W-4


@pytest.fixture
def windows_text(monkeypatch):
    """Windows の文字の書き方を真似る: newline を "\\n" と言わなければ、\\n を \\r\\n に替えて書く。"""
    real = pathlib.Path.write_text

    def write_text(self, data, encoding=None, errors=None, newline=None):
        if newline is None:
            data = data.replace("\n", "\r\n")
        return real(self, data, encoding=encoding, errors=errors, newline=newline)

    monkeypatch.setattr(pathlib.Path, "write_text", write_text)


def _md(word: str) -> str:
    p = Public(id=RID, place="徳島県", since="2026-11-06", name="にじ", word=word, language="ja")
    p.days["2026-11-06"] = [Line("did", "見ただけ")]
    return p.render()


def test_public_files_keep_lf_on_windows(tmp_path, windows_text):
    st = make(tmp_path)
    P.publish(st, TOKEN, _md("草。"))
    P.note_publisher(st, RID, "てすと")
    st2 = make(tmp_path, publish_review=True)
    P.publish(st2, TOKEN, _md("書き直し"))
    P.return_pending(st2, RID, "直してください")
    P.publish(st2, TOKEN, _md("もう一度"))
    (row,) = P.pending(st2)
    P.approve(st2, RID, row["sha256"])
    written = [
        st.public_dir / f"{RID}.md",
        st.owners_path,
        P.publishers_path(st),
        P.returned_path(st2),
    ]
    for f in written:
        assert f.is_file(), f
        assert b"\r" not in f.read_bytes(), f


# ---- 検-034 の続き（登録用のコード、login.enrol）


def test_expired_and_revoked_enrol_codes_are_denied_under_their_name(tmp_path, keyfile):
    from seed.server import passkey

    if not passkey.available():
        pytest.skip("webauthn の部品が無い")
    st = make(tmp_path, public_url="http://localhost:8010")
    old = gate.add(st.tokens_path, "古い人", [gate.ENROLL], 1, today=dt.date(2020, 1, 1))
    gone = gate.add(st.tokens_path, "取り消した人", [gate.ENROLL], 7)
    gate.revoke(st.tokens_path, "取り消した人")
    c = TestClient(create_app(st))
    path = "/api/passkey/register/options"
    assert c.post(path, headers=hdr(old)).json()["reason"] == "expired"
    assert c.post(path, headers=hdr(gone)).json()["reason"] == "revoked"
    assert c.post(path, headers=hdr("x" * 24)).json()["reason"] == "unknown"
    got = lines_of(st)
    assert ("古い人", "passkey.register", "断った: expired") in got
    assert ("取り消した人", "passkey.register", "断った: revoked") in got
    assert ("?", "passkey.register", "断った: unknown") in got
    assert st.tries._fails  # 間違えた回数には今まで通り数える
