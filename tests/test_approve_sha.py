# SPDX-License-Identifier: AGPL-3.0-or-later
"""検-040: 「載せる」は、読んだ版の sha256 を受け、今の預かりと同じ時だけ載せる。

一覧（GET /api/admin/pending）の一件ごとに sha256（md のバイトと、預かりの写真を名の順に、名と中身）。
approve の本文 {"sha256": ...}。無い・形が違う → 400 bad_sha。違う → 409 changed（記録に「<id> 断った: changed」）。
"""

import base64
import os
import threading

import pytest
from fastapi.testclient import TestClient

from seed import lookup as L
from seed.records import Line, Public
from seed.server import gate
from seed.server import publish as P
from seed.server.main import create_app
from seed.server.settings import Settings

TOKEN = "t" * 32
INVITE = "inv-test-code-1234"
RID = "2026-11-06-yoshino-ai-1"
A, B = "2026-11-06_090000.jpg", "2026-11-06_100000.jpg"


@pytest.fixture(autouse=True)
def no_lookup(monkeypatch):
    monkeypatch.setattr(L, "_load", lambda: None)
    L.clear_cache()
    yield
    L.clear_cache()


@pytest.fixture
def keyfile(tmp_path, monkeypatch):
    k = tmp_path / "log-key"
    k.write_bytes(b"approve-test-key-not-a-secret-0")
    os.chmod(k, 0o600)
    monkeypatch.setenv("KAGI_LOG_KEY_FILE", str(k))
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    return k


def md(word="草が伸びた。", *names):
    p = Public(id=RID, place="徳島県", since="2026-11-06", name="にじ", word=word, language="ja")
    p.days["2026-11-06"] = [*(Line("photo", n) for n in names), Line("did", "見ただけ")]
    return p.render()


def jpeg(tmp_path, name, color=(10, 120, 30)):
    from PIL import Image

    path = tmp_path / "in" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48), color).save(path, "JPEG")
    return base64.b64encode(path.read_bytes()).decode()


@pytest.fixture
def setup(tmp_path, keyfile):
    ledger = tmp_path / "etc" / "tokens.json"
    admin = gate.add(ledger, "動かす人", ["admin"], 90)
    st = Settings(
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
        audit_path=tmp_path / "audit" / "audit.log",
        publish_review=True,
    )
    c = TestClient(create_app(st))
    return c, st, {"X-Seed-Invite": admin}


def listed(c, hdr) -> dict:
    (row,) = c.get("/api/admin/pending", headers=hdr).json()["pending"]
    return row


def approve(c, hdr, body=None, **kw):
    return c.post(
        f"/api/admin/pending/{RID}/approve", headers=hdr, **({"json": body} if body is not None else kw)
    )


def audit_lines(c, hdr):
    return [
        (x["actor"], x["action"], x["detail"]) for x in c.get("/api/admin/audit", headers=hdr).json()["lines"]
    ]


def test_pending_lists_the_sha_of_the_whole_held_version(setup, tmp_path):
    c, st, hdr = setup
    P.publish(st, TOKEN, md("草。", A), {A: jpeg(tmp_path, A)})
    row = listed(c, hdr)
    held = tmp_path / "pending"
    want = P.held_sha256((held / f"{RID}.md").read_bytes(), {A: (held / "photos" / RID / A).read_bytes()})
    assert row["sha256"] == want and len(want) == 64
    # 写真だけを差し替えた版も違う値になる
    (held / "photos" / RID / A).write_bytes((held / "photos" / RID / A).read_bytes() + b"\0")
    assert listed(c, hdr)["sha256"] != want
    # 名と中身の境目をずらしても同じ値にならない
    assert P.held_sha256(b"x", {"ab": b"c"}) != P.held_sha256(b"x", {"a": b"bc"})
    assert P.held_sha256(b"xa", {}) != P.held_sha256(b"x", {"a": b""})


def test_approve_needs_the_sha(setup):
    c, st, hdr = setup
    P.publish(st, TOKEN, md())
    for body in ({}, {"sha256": ""}, {"sha256": "0" * 63}, {"sha256": "g" * 64}, {"sha256": 1}, ["x"]):
        r = approve(c, hdr, body)
        assert r.status_code == 400 and r.json()["error"] == "bad_sha", body
    r = approve(c, {**hdr, "content-type": "application/json"}, content=b"not json")
    assert r.status_code == 400 and r.json()["error"] == "bad_sha"
    assert approve(c, hdr, content=b"").status_code == 400
    assert (st.pending_dir / f"{RID}.md").is_file()  # 載っていない
    r = approve(c, hdr, {"sha256": listed(c, hdr)["sha256"]})
    assert r.status_code == 200 and r.json()["state"] == "public"


def test_approve_refuses_a_version_sent_after_it_was_read(setup):
    c, st, hdr = setup
    P.publish(st, TOKEN, md("読んだ版"))
    seen = listed(c, hdr)["sha256"]
    P.publish(st, TOKEN, md("後から送った版"))  # 見回る人が読んだ後、押す前に
    r = approve(c, hdr, {"sha256": seen})
    assert r.status_code == 409 and r.json()["error"] == "changed"
    assert not (st.public_dir / f"{RID}.md").exists()
    assert ("動かす人", "admin.approve", f"{RID} 断った: changed") in audit_lines(c, hdr)
    # 読み直した値なら載る。載ったのは読み直した版
    now = listed(c, hdr)
    assert "後から送った版" in now["markdown"]
    assert approve(c, hdr, {"sha256": now["sha256"].upper()}).status_code == 200
    assert "後から送った版" in (st.public_dir / f"{RID}.md").read_text("utf-8")
    assert ("動かす人", "admin.approve", RID) in audit_lines(c, hdr)


def test_approve_refuses_when_only_a_photo_changed(setup, tmp_path):
    c, st, hdr = setup
    P.publish(st, TOKEN, md("草。", A), {A: jpeg(tmp_path, A)})
    seen = listed(c, hdr)["sha256"]
    P.publish(st, TOKEN, md("草。", A), {A: jpeg(tmp_path, A, (200, 10, 10))})  # 同じ文、違う写真
    assert approve(c, hdr, {"sha256": seen}).status_code == 409
    assert not (st.public_dir / "photos" / RID).exists()


def test_approve_puts_out_the_bytes_it_compared(setup, tmp_path, monkeypatch):
    """比べた後、移す前に預かりが差し替えられても、載るのは比べたバイト（読んだのは一度だけ）。"""
    c, st, hdr = setup
    P.publish(st, TOKEN, md("比べた版", A), {A: jpeg(tmp_path, A)})
    row = listed(c, hdr)
    held_photo = (st.pending_dir / "photos" / RID / A).read_bytes()
    real = P._write_atomic
    swapped = threading.Event()

    def write(path, data):
        if not swapped.is_set():  # 一つ目を書く時に、預かりを外から書き換える
            swapped.set()
            (st.pending_dir / f"{RID}.md").write_text(md("差し替えた版", A), "utf-8")
            (st.pending_dir / "photos" / RID / A).write_bytes(b"\xff\xd8\xffswapped")
        real(path, data)

    monkeypatch.setattr(P, "_write_atomic", write)
    assert approve(c, hdr, {"sha256": row["sha256"]}).status_code == 200
    assert swapped.is_set()
    assert "比べた版" in (st.public_dir / f"{RID}.md").read_text("utf-8")
    assert (st.public_dir / "photos" / RID / A).read_bytes() == held_photo


def test_approve_function_takes_the_sha(setup):
    c, st, hdr = setup
    P.publish(st, TOKEN, md())
    with pytest.raises(P.Changed):
        P.approve(st, RID, "0" * 64)
    P.approve(st, RID, listed(c, hdr)["sha256"])
    assert (st.public_dir / f"{RID}.md").is_file()
    with pytest.raises(P.PublishError) as e:
        P.approve(st, RID, "0" * 64)
    assert e.value.status == 404
