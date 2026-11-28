# SPDX-License-Identifier: AGPL-3.0-or-later
"""確かめ直しの残り（検-100、103、111 と、消去の短い待ち）。A2。"""

from __future__ import annotations

import os
import time

import pytest
from fastapi.testclient import TestClient
from test_hold_a2_app import (
    URL,
    app_token,
    bearer,
    enrol,
    fake_decode,
    jpeg,
    make,
    me_login,
    new_key,
    send_photos,
)

from seed.hold import receive as RC
from seed.hold import write_json
from seed.hold.app import DELETE_WAIT
from seed.hold.context import PHOTO_SLOTS, SLOT_WAIT
from seed.hold.tokens import APP


@pytest.fixture
def one(tmp_path, monkeypatch):
    monkeypatch.setattr(RC.D, "decode", fake_decode)
    app, ctx = make(tmp_path)
    c = TestClient(app, base_url=URL)
    pid, key = enrol(c, ctx)
    return app, ctx, c, pid, key, app_token(c, key)


def _held_chunks(app, ctx, n):
    """n 人が 2 本ずつ動画の塊を受けている形（人ごとの数えを埋める）。"""
    people = []
    for i in range(n):
        pid = ctx.people.create(f"人{i}")
        for _ in range(2):
            h = ctx.active.enter(pid, 2)
            h.__enter__()
            people.append(h)
    return people


def test_video_chunks_of_others_do_not_block_photos(one):
    app, ctx, c, _pid, _key, t = one
    held = _held_chunks(app, ctx, 4)  # 八本
    try:
        assert send_photos(c, t, [jpeg()]).status_code == 200
    finally:
        for h in held:
            h.__exit__(None, None, None)


def test_photo_bundles_are_capped_and_the_next_waits_then_503(one, monkeypatch):
    _app, ctx, c, _pid, _key, t = one
    called = []
    monkeypatch.setattr(RC, "store_photos", lambda *a, **k: called.append(1))
    slots = ctx.photo_slots
    assert slots.n == PHOTO_SLOTS == 6
    monkeypatch.setattr(slots, "wait", 0.5)
    for _ in range(PHOTO_SLOTS):  # 六本の束がメモリに在る
        assert slots.take()
    try:
        start = time.monotonic()
        r = send_photos(c, t, [jpeg()])
        assert r.status_code == 503 and r.json()["error"] == "busy_all" and called == []
        assert time.monotonic() - start >= 0.5  # すぐ断らずに待った
        r = c.post("/api/video/start", headers=bearer(t), json={"size": 10, "sha256": "0" * 64})
        assert r.status_code == 200  # 動画は全体の席を使わない
    finally:
        for _ in range(PHOTO_SLOTS):
            slots.give()
    assert send_photos(c, t, [jpeg()]).status_code == 200
    assert SLOT_WAIT == 3.0


def test_removing_a_passkey_cuts_its_app_entries_and_page_marks(one):
    app, ctx, c, pid, key, t1 = one
    c2 = TestClient(app, base_url=URL)
    mark = me_login(c, key)
    key2 = new_key()
    h = {"x-seed-page": mark}
    o = c.post("/me/passkeys", headers=h, json={}).json()
    c.post("/me/passkeys", headers=h, json={"state": o["state"], "credential": key2.register(o["options"])})
    t2 = app_token(c2, key2)
    mark2 = me_login(c2, key2)
    rows = {r["id"] for r in ctx.tokens.apps(pid)}
    assert len(rows) == 2
    page = c2.get("/me").text
    import re

    refs = re.findall(r'class="small key-revoke" type="button" data-id="([0-9a-f]+)"', page)
    import hashlib

    from seed.server import passkey as PK

    ref1 = hashlib.sha256(PK.load(ctx.passkeys_path)[0]["id"].encode()).hexdigest()[:16]
    assert ref1 in refs
    r = c2.post(f"/me/passkeys/{ref1}/revoke", headers={"x-seed-page": mark2}, json={})
    assert r.status_code == 200
    assert ctx.tokens.check(t1, APP) is None  # key で作った入口は切れた
    assert ctx.tokens.check(t2, APP) is not None  # key2 の物は残る
    assert "パスキーで入る" in c.get("/me").text  # key で入った本人の頁の印も切れた
    assert "パスキーで入る" not in c2.get("/me").text
    assert "sha256" not in str(ctx.tokens.apps(pid))


def test_delete_answers_quickly_and_continues(one):
    _app, ctx, c, pid, key, _t = one
    mark = me_login(c, key)
    hold = ctx.active.enter(pid)
    hold.__enter__()
    start = time.monotonic()
    r = c.post("/me/delete", headers={"x-seed-page": mark}, json={})
    took = time.monotonic() - start
    assert r.status_code == 202 and r.json()["deleted"] == "pending"
    assert DELETE_WAIT <= took < DELETE_WAIT + 5
    hold.__exit__(None, None, None)
    for _ in range(100):
        if ctx.people.get(pid)["state"] == "deleted":
            break
        time.sleep(0.05)
    assert ctx.people.get(pid)["state"] == "deleted"


def test_write_json_chowns_only_when_the_owner_differs(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(os, "chown", lambda *a: calls.append(a))
    p = tmp_path / "a.json"
    write_json(p, {"x": 1})
    write_json(p, {"x": 2})
    assert calls == []  # 新しく作った時も、持ち主が同じ時も呼ばない
    real = os.stat

    def other_owner(path, *a, **k):
        st = real(path, *a, **k)
        if str(path).endswith(".tmp"):
            return os.stat_result(
                (st.st_mode, st.st_ino, st.st_dev, st.st_nlink, st.st_uid + 1, st.st_gid) + tuple(st)[6:10]
            )
        return st

    monkeypatch.setattr(os, "stat", other_owner)
    write_json(p, {"x": 3})
    assert len(calls) == 1
