# SPDX-License-Identifier: AGPL-3.0-or-later
"""passkey.py の人の id の欄（設計書 §5.27 の 9）と、body.py の移し（main を import しない）。"""

from __future__ import annotations

import subprocess
import sys

import pytest
from softkey import SoftKey, b64u

from seed.server import body as B
from seed.server import passkey as PK

A, B_ = "a" * 16, "b" * 16


@pytest.fixture
def path(tmp_path):
    return tmp_path / "passkeys.json"


def add(path, nick, cred, person=None, scope=("read",)):
    user = PK.user_handle(PK.load(path), nick, person=person)
    return PK.add(path, nick, list(scope), cred, "pk-" + cred, 0, user, person=person)


def test_same_nick_two_people_are_kept_apart(path):
    add(path, "たろう", "k1", person=A)
    add(path, "たろう", "k2", person=B_)
    keys = PK.load(path)
    assert PK.live_ids(keys, "たろう", person=A) == ["k1"]
    assert PK.live_ids(keys, "たろう", person=B_) == ["k2"]
    assert PK.live_ids(keys, "", person=A) == ["k1"]  # 呼び名は見ない
    ua, ub = PK.user_handle(keys, "たろう", person=A), PK.user_handle(keys, "たろう", person=B_)
    assert ua != ub
    assert ua == PK.person_handle(A) == b64u(A.encode())
    assert PK.find(keys, "k1")["person"] == A and PK.find(keys, "k1")["user"] == ua
    assert [r["id"] for r in PK.rows(path, person=A)] == ["k1"]
    assert len(PK.rows(path)) == 2


def test_revoke_by_person(path):
    add(path, "たろう", "k1", person=A)
    add(path, "たろう", "k2", person=B_)
    add(path, "たろう", "k3")  # 公開の seed の形（person 無し）
    assert PK.revoke(path, person=A) == 1
    keys = PK.load(path)
    assert not PK.live(PK.find(keys, "k1"))
    assert PK.live(PK.find(keys, "k2")) and PK.live(PK.find(keys, "k3"))
    book = PK.PasskeyBook(path)
    assert book.find("k1") == (None, "revoked")
    assert book.find("k2")[0]["person"] == B_


def test_user_must_come_from_the_person(path):
    with pytest.raises(PK.PasskeyError):
        PK.add(path, "x", ["read"], "k1", "pk", 0, PK.person_handle(B_), person=A)
    with pytest.raises(PK.PasskeyError):
        PK.add(path, "x", ["read"], "k1", "pk", 0, b64u(b"random-16-bytes!"), person=A)
    with pytest.raises(PK.PasskeyError):
        PK.person_handle("")


def test_bad_person_field_in_the_file_is_refused(path):
    add(path, "x", "k1", person=A)
    text = path.read_text().replace(f'"person": "{A}"', '"person": 3')
    path.write_text(text)
    with pytest.raises(PK.PasskeyError):
        PK.load(path)


def test_without_person_the_old_behaviour_stays(path):
    add(path, "たろう", "k1")
    add(path, "たろう", "k2")
    keys = PK.load(path)
    assert "person" not in PK.find(keys, "k1")
    assert PK.live_ids(keys, "たろう") == ["k1", "k2"]
    assert PK.user_handle(keys, "たろう") == PK.find(keys, "k1")["user"] == PK.find(keys, "k2")["user"]
    assert PK.user_handle(keys, "じろう") != PK.find(keys, "k1")["user"]
    assert PK.revoke(path, "たろう") == 2
    assert not PK.live_ids(PK.load(path), "たろう")


def test_person_rows_are_not_matched_by_nick_in_the_old_calls(path):
    add(path, "たろう", "k1", person=A)
    add(path, "たろう", "k2")
    keys = PK.load(path)
    assert PK.live_ids(keys, "たろう") == ["k1", "k2"]  # 呼び名で引くのは今の公開の seed の形のまま
    assert PK.live_ids(keys, "たろう", person=B_) == []


def test_login_with_a_person_handle():
    """person から作った利用者の番号で、登録と入るが通る。端末が別の人の番号を返せば断る。"""
    rp, origin = "localhost", "http://localhost:8010"
    key = SoftKey(origin=origin, rp_id=rp)
    user = PK.person_handle(A)
    options, challenge = PK.registration_options(rp, "seed", "たろう", user, [])
    assert options["user"]["id"] == user
    got = PK.verify_registration(key.register(options), challenge, rp, origin)
    entry = {"public_key": got["public_key"], "sign_count": got["sign_count"], "user": user, "person": A}
    o, c = PK.login_options(rp)
    PK.verify_login(key.login(o), c, rp, origin, entry)
    o, c = PK.login_options(rp)
    with pytest.raises(PK.Rejected) as e:
        PK.verify_login(key.login(o, user=B_.encode()), c, rp, origin, entry)
    assert e.value.reason == "user"


# ---- body.py の移し


def test_body_does_not_import_main():
    code = "import sys, seed.server.body; print('seed.server.main' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


def test_main_keeps_the_old_names():
    from seed.server import login
    from seed.server import main as M

    for name in (
        "TooLarge",
        "SlowBody",
        "BODY_WAIT",
        "BODY_TOTAL_MIN",
        "BODY_RATE_MIN",
        "body_total",
        "_declared",
        "_next",
        "_counted",
        "BodyLimit",
        "_error",
        "SLOW",
        "TOO_LARGE_BODY",
    ):
        assert getattr(M, name) is getattr(B, name), name
    assert login._counted is B._counted and login.TooLarge is B.TooLarge


def test_body_limit_with_its_own_table():
    """預かりが自分の表で使える形: limit_of に無い口は素通し、在る口は上限で 413。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.post("/small")
    async def small(data: dict):
        return {"n": len(data)}

    @app.post("/free")
    async def free(data: dict):
        return {"n": len(data)}

    app.add_middleware(B.BodyLimit, limit_of=lambda m, p: 16 if p == "/small" else None)
    c = TestClient(app)
    assert c.post("/small", json={"a": 1}).status_code == 200
    r = c.post("/small", json={"a": "x" * 100})
    assert r.status_code == 413 and r.json() == {"error": "too_large", "detail": [B.TOO_LARGE_BODY]}
    assert c.post("/free", json={"a": "x" * 100}).status_code == 200
