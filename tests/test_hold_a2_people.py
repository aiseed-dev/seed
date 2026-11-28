# SPDX-License-Identifier: AGPL-3.0-or-later
"""預かりの口で、人を分ける・消す時に待つ・パスキーで入る手（設計書 §5.27 の 13、14、17、20、29）。A2。"""

from __future__ import annotations

import hashlib
import io
import secrets
import threading
import time
import zipfile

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
    mp4,
    new_key,
    send_photos,
)

from seed.hold import receive as RC
from seed.hold import sign as SG
from seed.hold.tokens import APP


@pytest.fixture
def two(tmp_path, monkeypatch):
    """二人（あ、び）。それぞれの client（cookie が別）、アプリの token、頁の印。"""
    monkeypatch.setattr(RC.D, "decode", fake_decode)
    app, ctx = make(tmp_path, quota_bytes=200_000)
    ca, cb = TestClient(app, base_url=URL), TestClient(app, base_url=URL)
    a, ka = enrol(ca, ctx, "あ")
    b, kb = enrol(cb, ctx, "び")
    ta, tb = app_token(ca, ka), app_token(cb, kb)
    send_photos(cb, tb, [jpeg(b"b-photo")], "- note: びの言葉")
    ma, mb = me_login(ca, ka), me_login(cb, kb)
    return app, ctx, (a, ka, ca, ta, ma), (b, kb, cb, tb, mb)


def test_one_person_cannot_reach_the_others_things(two):
    """A の token と cookie で、B の物が何も引けない（受ける、本人の頁、繋がり、持ち出し、消去、数え）。"""
    app, ctx, (a, _ka, ca, ta, ma), (b, _kb, cb, tb, mb) = two
    fb = ctx.people.folder(b)
    b_files = sorted(p.relative_to(fb).as_posix() for p in fb.rglob("*") if p.is_file())

    # 受ける: A の token の写真は A のフォルダーにだけ入る
    r = send_photos(ca, ta, [jpeg(b"a-photo")], "- note: あの言葉")
    assert r.status_code == 200
    assert sorted(p.relative_to(fb).as_posix() for p in fb.rglob("*") if p.is_file()) == b_files
    assert "あの言葉" not in "".join(p.read_text("utf-8", "ignore") for p in fb.rglob("*.md"))

    # 動画: B の upload の名を、A の token で使えない
    body = mp4(10)
    up = cb.post("/api/video/start", headers=bearer(tb), json={"size": len(body), "sha256": "0" * 64}).json()[
        "upload"
    ]
    assert ca.put(f"/api/video/{up}/0", headers=bearer(ta), content=body).status_code == 404
    assert ca.post(f"/api/video/{up}/done", headers=bearer(ta)).status_code == 404

    # 繋がりの一覧と取り消し
    ctx.tokens.issue_connection(b, ["read"], "client-b")
    fam = ctx.tokens.connectors(b)[0]["family"]
    page_a = ca.get("/me").text
    assert "client-b" not in page_a and fam not in page_a and "び" not in page_a
    r = ca.post(f"/me/connections/{fam}/revoke", headers={"x-seed-page": ma}, json={})
    assert r.status_code == 404
    assert ctx.tokens.connectors(b)[0]["family"] == fam
    # A の cookie に B の頁の印を付けても通らない
    assert ca.post("/me/connect", headers={"x-seed-page": mb}).status_code == 403
    assert not ctx.windows.is_open(b)
    # アプリの窓も、A の token は A の窓だけ
    ca.post("/api/connect-window", headers=bearer(ta))
    assert ctx.windows.is_open(a) and not ctx.windows.is_open(b)

    # 持ち出し: A の zip に B の物は無い
    z = ca.post("/me/export", data={"page": ma})
    names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
    text = b"".join(zipfile.ZipFile(io.BytesIO(z.content)).read(n) for n in names)
    assert b"b-photo" not in text and "びの言葉".encode() not in text
    assert b"a-photo" in text

    # 数え: A の量に B の物は入らない
    fa = ctx.people.folder(a)
    assert ctx.people.usage(a) == sum(p.stat().st_size for p in fa.rglob("*") if p.is_file())
    assert ctx.people.usage(b) == sum(p.stat().st_size for p in fb.rglob("*") if p.is_file())
    cb.put(f"/api/video/{up}/0", headers=bearer(tb), content=body)
    assert app.state.videos.pending_bytes(b) == len(body) and app.state.videos.pending_bytes(a) == 0

    # 消去: A が消しても B は残る
    r = ca.post("/me/delete", headers={"x-seed-page": ma}, json={})
    assert r.status_code == 200
    assert ctx.people.folder(b) == fb and fb.is_dir()
    assert sorted(p.relative_to(fb).as_posix() for p in fb.rglob("*") if p.is_file()) == b_files
    assert ctx.tokens.check(tb, APP).person == b
    assert send_photos(cb, tb, [jpeg()]).status_code == 200
    assert ctx.tokens.connectors(b)


def test_quota_of_one_person_does_not_stop_the_other(two):
    _app, _ctx, (_a, _ka, ca, ta, _ma), (_b, _kb, cb, tb, _mb) = two
    for _ in range(20):
        if send_photos(ca, ta, [jpeg(secrets.token_bytes(15000))]).status_code == 507:
            break
    else:
        pytest.fail("A が量を超えなかった")
    assert send_photos(cb, tb, [jpeg()]).status_code == 200


def test_delete_waits_for_a_running_receive(tmp_path, monkeypatch):
    """消す手は、走っている受けが済むまでフォルダーを消さない（§5.27 の 29 の (c)）。"""
    go = threading.Event()
    inside = threading.Event()

    def slow_decode(raw, kind, **kw):
        inside.set()
        assert go.wait(20)
        return fake_decode(raw, kind, **kw)

    monkeypatch.setattr(RC.D, "decode", slow_decode)
    app, ctx = make(tmp_path)
    c = TestClient(app, base_url=URL)
    pid, key = enrol(c, ctx)
    t = app_token(c, key)
    mark = me_login(c, key)
    folder = ctx.people.folder(pid)
    got = {}

    def receive():
        got["recv"] = send_photos(TestClient(app, base_url=URL), t, [jpeg()]).status_code

    def delete():
        got["del"] = c.post("/me/delete", headers={"x-seed-page": mark}, json={}).status_code

    r = threading.Thread(target=receive)
    r.start()
    assert inside.wait(20)
    assert ctx.active.running(pid) == 1
    d = threading.Thread(target=delete)
    d.start()
    time.sleep(0.5)
    assert d.is_alive() and folder.is_dir()  # 待っている
    assert ctx.people.get(pid)["state"] == "closed"  # (a) は済んだ
    go.set()
    r.join(20)
    d.join(20)
    assert not r.is_alive() and not d.is_alive()
    # 走っていた受けは、置く前に台帳を読み直して閉じた印を見て断る（何も残さない）
    assert got["del"] == 200 and got["recv"] == 403
    assert not folder.exists()
    assert ctx.people.get(pid)["state"] == "deleted"


def test_receive_after_close_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(RC.D, "decode", fake_decode)
    app, ctx = make(tmp_path)
    c = TestClient(app, base_url=URL)
    pid, _key = enrol(c, ctx)
    ctx.people._close(pid)  # 消す順の (a) だけが済んだ所
    assert pid not in [p for p in ctx.people._entries() if ctx.people.is_open(p)]
    with ctx.active.enter(pid), pytest.raises(Exception) as e:
        RC.store_photos(ctx, pid, [jpeg()])
    assert type(e.value).__name__ == "NoFolder"


# ---- パスキーで入る手（Sign）


def test_sign_binds_the_challenge_to_its_permission(tmp_path):
    app, ctx = make(tmp_path)
    c = TestClient(app, base_url=URL)
    pid, key = enrol(c, ctx)
    s = ctx.sign
    state, options = s.begin("authorize", {"client_id": "x", "scope": "read"}, ip="10.0.0.1")
    cred = key.login(options)
    with pytest.raises(SG.Rejected) as e:
        s.finish(state, cred, {"client_id": "y", "scope": "read"}, ip="10.0.0.1")
    assert e.value.reason == "bind"
    with pytest.raises(SG.Rejected) as e:  # 一度だけ
        s.finish(state, cred, {"client_id": "x", "scope": "read"})
    assert e.value.reason == "state"
    state, options = s.begin("authorize", {"client_id": "x"})
    assert s.finish(state, key.login(options), {"client_id": "x"}) == pid


def test_sign_refuses_a_rewound_count_and_counts_by_key(tmp_path):
    app, ctx = make(tmp_path)
    c = TestClient(app, base_url=URL)
    pid, key = enrol(c, ctx)
    s = ctx.sign
    state, options = s.begin("me", {})
    assert s.finish(state, key.login(options, count=5), {}) == pid
    state, options = s.begin("me", {})
    with pytest.raises(SG.Rejected) as e:
        s.finish(state, key.login(options, count=3), {})
    assert e.value.reason == "verify"
    # 同じ鍵の間違いを重ねると、番地を替えても止まる（番地の数えは緩い）
    for i in range(SG.KEY_TRIES):
        state, options = s.begin("me", {}, ip=f"10.1.0.{i}")
        with pytest.raises(SG.Rejected):
            s.finish(state, key.login(options, uv=False), {}, ip=f"10.1.0.{i}")
    state, options = s.begin("me", {}, ip="10.2.0.1")
    with pytest.raises(SG.Rejected) as e:
        s.finish(state, key.login(options, count=9), {}, ip="10.2.0.1")
    assert e.value.reason == "tries"
    # 同じ番地のほかの人（ほかの鍵）は止まらない
    other = new_key()
    pid2, other = enrol(c, ctx, "ほか")
    state, options = s.begin("me", {}, ip="10.1.0.0")
    assert s.finish(state, other.login(options), {}, ip="10.1.0.0") == pid2


def test_sign_refuses_closed_people(tmp_path):
    app, ctx = make(tmp_path)
    c = TestClient(app, base_url=URL)
    pid, key = enrol(c, ctx)
    ctx.people.suspend(pid)
    state, options = ctx.sign.begin("me", {})
    with pytest.raises(SG.Rejected) as e:
        ctx.sign.finish(state, key.login(options), {})
    assert e.value.reason == "suspended"


def test_windows_last_ten_minutes(tmp_path):
    from seed.hold.windows import Windows

    t = [0.0]
    w = Windows(clock=lambda: t[0])
    w.open("p1")
    assert w.is_open("p1") and not w.is_open("p2")
    t[0] = 599.0
    assert w.is_open("p1")
    t[0] = 600.0
    assert not w.is_open("p1")
    w.open("p1")
    w.close("p1")
    assert not w.is_open("p1")


# ---- 別の過程（管理の命令）が、受けの途中で消す


def _other_process_delete(ctx, pid, full=True):
    """admin の delete と同じ事を、この過程のメモリを使わずに（新しい People と HoldTokens で）する。"""
    from seed.hold.people import People
    from seed.hold.tokens import HoldTokens

    people = People(ctx.settings)
    if full:
        people.delete_person(pid, HoldTokens(ctx.settings, people), ctx.passkeys_path)
    else:
        people._close(pid)  # 閉じた印だけ（フォルダーを消す前）


def _leftovers(ctx) -> list[str]:
    return [p.name for p in ctx.settings.tmp_dir.iterdir() if p.name.startswith("recv-")]


@pytest.fixture
def one(tmp_path, monkeypatch):
    monkeypatch.setattr(RC.D, "decode", fake_decode)
    app, ctx = make(tmp_path)
    c = TestClient(app, base_url=URL)
    pid, key = enrol(c, ctx)
    return app, ctx, c, pid, app_token(c, key)


def test_delete_from_another_process_before_placing_leaves_nothing(one, monkeypatch):
    _app, ctx, c, pid, t = one
    folder = ctx.settings.people_dir / pid
    real = RC._Writes.run

    def run(self, fn):  # 一時の物を書いた後、人のフォルダーに置く前
        _other_process_delete(ctx, pid)
        return real(self, fn)

    monkeypatch.setattr(RC._Writes, "run", run)
    r = send_photos(c, t, [jpeg(), jpeg()])
    assert r.status_code == 403
    assert not folder.exists()  # 根を作り直さない
    assert _leftovers(ctx) == []


def test_close_from_another_process_after_placing_removes_what_was_placed(one, monkeypatch):
    _app, ctx, c, pid, t = one
    folder = ctx.settings.people_dir / pid
    assert list(folder.iterdir()) == []
    real = RC._observation

    def observation(*a, **k):  # 置いた後、終わりの確かめの前
        out = real(*a, **k)
        _other_process_delete(ctx, pid, full=False)
        return out

    monkeypatch.setattr(RC, "_observation", observation)
    r = send_photos(c, t, [jpeg()])
    assert r.status_code == 403
    assert list(folder.iterdir()) == []  # 置いた物も、作った dir も消した
    assert _leftovers(ctx) == []


def test_video_done_after_another_process_delete_leaves_nothing(one, monkeypatch):
    _app, ctx, c, pid, t = one
    folder = ctx.settings.people_dir / pid
    body = mp4(500)
    sha = hashlib.sha256(body).hexdigest()
    up = c.post("/api/video/start", headers=bearer(t), json={"size": len(body), "sha256": sha}).json()[
        "upload"
    ]
    assert c.put(f"/api/video/{up}/0", headers=bearer(t), content=body).status_code == 200
    real = RC._Writes.run

    def run(self, fn):  # 繋いで確かめた後、置く前
        _other_process_delete(ctx, pid)
        return real(self, fn)

    monkeypatch.setattr(RC._Writes, "run", run)
    r = c.post(f"/api/video/{up}/done", headers=bearer(t))
    assert r.status_code == 403
    assert not folder.exists()
    assert not (ctx.settings.tmp_dir / "video" / pid / up / "whole").exists()
