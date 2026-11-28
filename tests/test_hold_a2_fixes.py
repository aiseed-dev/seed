# SPDX-License-Identifier: AGPL-3.0-or-later
"""預かりの検査の指摘の直し（検-089、091、094〜096、098、100〜103、105〜107）。A2。"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient
from test_hold_a2_app import (
    PUBLIC,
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

from seed.hold import decode as D
from seed.hold import enrol as E
from seed.hold import receive as RC
from seed.hold.app import create_app, limit_of
from seed.hold.context import ACTIVE_MAX, HoldContext
from seed.hold.export import STALE
from seed.hold.settings import HoldSettings, HoldSettingsError
from seed.hold.tokens import APP
from seed.server import passkey as PK


@pytest.fixture
def one(tmp_path, monkeypatch):
    monkeypatch.setattr(RC.D, "decode", fake_decode)
    app, ctx = make(tmp_path)
    c = TestClient(app, base_url=URL)
    pid, key = enrol(c, ctx)
    return app, ctx, c, pid, key, app_token(c, key)


# ---- 検-091


def test_same_person_photos_at_once_all_land_in_the_observation(one, monkeypatch):
    app, ctx, _c, pid, _key, t = one
    real = RC._Writes.put

    def slow_put(self, path, tmp):  # 観察を読んでから置き換えるまでの間を広げる
        if path.parent.name == "observations":
            time.sleep(0.3)
        return real(self, path, tmp)

    monkeypatch.setattr(RC._Writes, "put", slow_put)
    got = []
    ths = [
        threading.Thread(target=lambda: got.append(send_photos(TestClient(app, base_url=URL), t, [jpeg()])))
        for _ in range(2)
    ]
    for th in ths:
        th.start()
    for th in ths:
        th.join(20)
    assert [r.status_code for r in got] == [200, 200]
    folder = ctx.people.folder(pid)
    obs = (folder / "observations" / f"{got[0].json()['observation']}.md").read_text()
    for r in got:
        assert r.json()["files"][0]["name"] in obs


def test_jpeg_and_heic_of_the_same_second_keep_their_own_small_copy(one, monkeypatch):
    _app, ctx, c, pid, _key, t = one

    def two_kinds(raw, kind, **kw):
        fmt = "heic" if raw.startswith(b"HEIC") else "jpeg"
        return D.Decoded(fmt, 4, 4, fake_decode(jpeg(), "photo").taken, None, None, b"small-" + fmt.encode())

    monkeypatch.setattr(RC.D, "decode", two_kinds)
    r = send_photos(c, t, [jpeg(), b"HEIC" + os.urandom(16)])
    assert r.status_code == 200
    folder = ctx.people.folder(pid)
    names = [f["name"] for f in r.json()["files"]]
    assert names == ["photos/2026-11-05/142107.jpg", "photos/2026-11-05/142107.heic"]
    assert RC.small_path(names[0]) == "small/2026-11-05/142107.jpg.jpg"
    assert (folder / RC.small_path(names[0])).read_bytes() == b"small-jpeg"
    assert (folder / RC.small_path(names[1])).read_bytes() == b"small-heic"


def test_second_video_done_returns_the_same_answer_and_keeps_the_video(one):
    app, ctx, c, pid, _key, t = one
    body = mp4(3000)
    sha = hashlib.sha256(body).hexdigest()
    up = c.post("/api/video/start", headers=bearer(t), json={"size": len(body), "sha256": sha}).json()[
        "upload"
    ]
    c.put(f"/api/video/{up}/0", headers=bearer(t), content=body)
    got = []
    ths = [
        threading.Thread(
            target=lambda: got.append(
                TestClient(app, base_url=URL).post(f"/api/video/{up}/done", headers=bearer(t))
            )
        )
        for _ in range(2)
    ]
    for th in ths:
        th.start()
    for th in ths:
        th.join(20)
    assert [r.status_code for r in got] == [200, 200]
    assert got[0].json() == got[1].json() and got[0].json()["sha256"] == sha
    folder = ctx.people.folder(pid)
    assert hashlib.sha256((folder / got[0].json()["observation"]).read_bytes()).hexdigest() == sha
    assert c.post(f"/api/video/{up}/done", headers=bearer(t)).json() == got[0].json()


# ---- 検-100


def test_receives_per_person_are_capped(one):
    _app, ctx, c, pid, _key, t = one
    with ctx.active.enter(pid), ctx.active.enter(pid):
        assert ACTIVE_MAX == 2
        r = send_photos(c, t, [jpeg()])
        assert r.status_code == 429
        assert (
            c.post("/api/video/start", headers=bearer(t), json={"size": 10, "sha256": "0" * 64}).status_code
            == 429
        )
    assert send_photos(c, t, [jpeg()]).status_code == 200


def test_quota_is_seen_before_the_body_is_read(tmp_path, monkeypatch):
    monkeypatch.setattr(RC.D, "decode", fake_decode)
    app, ctx = make(tmp_path, quota_bytes=50_000)
    c = TestClient(app, base_url=URL)
    _pid, key = enrol(c, ctx)
    t = app_token(c, key)
    called = []
    monkeypatch.setattr(RC, "store_photos", lambda *a, **k: called.append(1))
    r = send_photos(c, t, [jpeg(os.urandom(60_000))])
    assert r.status_code == 507 and called == []


def test_parallel_chunks_cannot_pass_the_quota(tmp_path, monkeypatch):
    monkeypatch.setattr(RC.D, "decode", fake_decode)
    app, ctx = make(tmp_path, quota_bytes=6000)
    c = TestClient(app, base_url=URL)
    pid, key = enrol(c, ctx)
    t = app_token(c, key)
    v = app.state.videos
    up = c.post("/api/video/start", headers=bearer(t), json={"size": 5000, "sha256": "0" * 64}).json()[
        "upload"
    ]
    v.chunk_target(pid, up, 0, 2500)  # 一つ目の塊が受けている途中（取り置き 2500）
    v.chunk_target(pid, up, 1, 2500)
    with pytest.raises(RC.ReceiveError) as e:
        v.chunk_target(pid, up, 2, 2500)  # 並べた三つ目は、取り置きで越える
    assert e.value.status == 507
    with pytest.raises(RC.ReceiveError) as e:
        v.chunk_target(pid, up, 0, 10)  # 同じ番号を受けている途中
    assert e.value.status == 409
    v.release(pid, up, 0)
    v.release(pid, up, 1)
    assert v._reserved == {}


# ---- 検-089、101


def test_b_routes_get_size_and_time_limits():
    for path in ("/register", "/token", "/revoke"):
        assert limit_of("POST", path) == 4096
    for path in ("/authorize", "/authorize/begin", "/authorize/finish", "/authorize/approve"):
        assert limit_of("POST", path) == 64 * 1024
    assert limit_of("POST", "/mcp") is None


def test_slow_photo_body_is_408(one, monkeypatch):
    from seed.server import body as B

    _app, _ctx, c, _pid, _key, t = one

    async def slow(*a, **k):
        raise B.SlowBody
        yield b""

    import seed.hold.app as A

    monkeypatch.setattr(A, "_counted", slow)
    r = send_photos(c, t, [jpeg()])
    assert r.status_code == 408 and r.headers["cache-control"] == "no-store"


# ---- 検-094、103


def test_person_can_revoke_an_app_entry_and_remove_a_passkey(one):
    _app, ctx, c, pid, key, t = one
    mark = me_login(c, key)
    h = {"x-seed-page": mark}
    rows = [r for r in ctx.tokens._index().values() if r["person"] == pid and r["kind"] == APP]
    page = c.get("/me").text
    assert rows[0]["id"] in page and t not in page and rows[0]["sha256"] not in page
    # 最後のパスキーは外せない
    ref = hashlib.sha256(PK.load(ctx.passkeys_path)[0]["id"].encode()).hexdigest()[:16]
    assert PK.load(ctx.passkeys_path)[0]["id"] not in page
    assert c.post(f"/me/passkeys/{ref}/revoke", headers=h, json={}).status_code == 409
    key2 = new_key()
    o = c.post("/me/passkeys", headers=h, json={}).json()
    c.post("/me/passkeys", headers=h, json={"state": o["state"], "credential": key2.register(o["options"])})
    assert c.post(f"/me/passkeys/{ref}/revoke", headers=h, json={}).status_code == 200
    o = c.post("/api/login/options", json={}).json()
    r = c.post("/api/login/verify", json={"state": o["state"], "credential": key.login(o["options"])})
    assert r.json()["reason"] == "revoked"
    # key で入った頁の印と、key で作った入口は、外した時に切れた（検-103）
    assert c.post("/me/connect", headers=h).status_code == 401
    assert send_photos(c, t, [jpeg()]).status_code == 401
    # key2 で入り直し、key2 で作った入口を取り消す（無い行は 404）
    t2 = app_token(c, key2)
    h = {"x-seed-page": me_login(c, key2)}
    row2 = ctx.tokens.apps(pid)[0]["id"]
    assert c.post("/me/apps/nope/revoke", headers=h, json={}).status_code == 404
    assert c.post(f"/me/apps/{row2}/revoke", headers=h, json={}).status_code == 200
    assert send_photos(c, t2, [jpeg()]).status_code == 401


def test_revokes_need_the_reauth_window(one, monkeypatch):
    app, ctx, c, pid, key, t = one
    mark = me_login(c, key)
    s = app.state.sessions
    now = s.clock()
    monkeypatch.setattr(s, "clock", lambda: now + 301)
    row = next(r["id"] for r in ctx.tokens._index().values() if r["person"] == pid)
    r = c.post(f"/me/apps/{row}/revoke", headers={"x-seed-page": mark}, json={})
    assert r.status_code == 403 and r.json()["error"] == "reauth"
    assert c.post("/me/passkeys/x/revoke", headers={"x-seed-page": mark}, json={}).status_code == 403
    assert ctx.tokens.check(t, APP) is not None


# ---- 検-096、102、105


def test_delete_timeout_continues_in_the_background(one, monkeypatch):
    import seed.hold.app as A

    app, ctx, _c, pid, _key, _t = one
    folder = ctx.people.folder(pid)
    hold = ctx.active.enter(pid)
    hold.__enter__()  # 終わらない受けが一つ
    assert A.delete_account(ctx, app, pid, wait_max=0.1) is False
    assert ctx.people.get(pid)["state"] == "closed" and folder.exists()
    hold.__exit__(None, None, None)
    for _ in range(100):
        if ctx.people.get(pid)["state"] == "deleted":
            break
        time.sleep(0.05)
    assert ctx.people.get(pid)["state"] == "deleted" and not folder.exists()


def test_export_mark_clears_without_streaming(one):
    app, ctx, _c, pid, _key, _t = one
    ex = app.state.exports
    gen = ex.stream(pid, ctx.people.folder(pid))
    assert ex.claim(pid)
    gen.close()  # 一度も動かずに捨てられた
    assert not ex.claim(pid)
    now = ex.clock()
    ex.clock = lambda: now + STALE + 1
    assert ex.claim(pid)


def test_delete_leaves_no_id_or_nick_in_the_ledgers(one):
    _app, ctx, c, pid, key, t = one
    body = mp4(10)
    c.post("/api/video/start", headers=bearer(t), json={"size": len(body), "sha256": "0" * 64})
    mark = me_login(c, key)
    assert c.post("/me/delete", headers={"x-seed-page": mark}, json={}).status_code == 200
    root = ctx.settings.root
    for p in root.rglob("*"):
        if p.is_file() and p.name != "people.json":
            text = p.read_text("utf-8", "ignore")
            assert pid not in text and "あい" not in text, p
    assert not (ctx.settings.tmp_dir / "video" / pid).exists()
    assert pid not in E.enrol_path(ctx.settings).read_text()


def test_resume_at_start_removes_pending_videos_of_closed_people(tmp_path, monkeypatch):
    monkeypatch.setattr(RC.D, "decode", fake_decode)
    app, ctx = make(tmp_path)
    c = TestClient(app, base_url=URL)
    pid, key = enrol(c, ctx)
    t = app_token(c, key)
    c.post("/api/video/start", headers=bearer(t), json={"size": 10, "sha256": "0" * 64})
    assert (ctx.settings.tmp_dir / "video" / pid).exists()
    ctx.people._close(pid)  # 消しかけで止まった
    _app2, ctx2 = make(tmp_path)
    assert ctx2.people.get(pid)["state"] == "deleted"
    assert not (ctx2.settings.tmp_dir / "video" / pid).exists()


# ---- 検-106、098 の 10


def test_https_without_decoder_does_not_start(tmp_path):
    root = tmp_path / "hold"
    root.mkdir()
    with pytest.raises(HoldSettingsError):
        create_app(ctx=HoldContext(HoldSettings(root=root, public_url="https://hold.example.org")))
    create_app(ctx=HoldContext(HoldSettings(root=root, public_url=PUBLIC)))  # 手元の http は子で解く


def test_decoder_child_survives_a_low_inherited_cpu_hard_limit(monkeypatch):
    """受け継いだ RLIMIT_CPU の hard が低くても、子は落ちずに写真を解く。"""
    import io

    from PIL import Image
    from test_photos import make_jpeg  # noqa: F401

    buf = io.BytesIO()
    Image.new("RGB", (32, 24), (10, 120, 30)).save(buf, "JPEG")
    script = (
        "import os,resource,sys;resource.setrlimit(resource.RLIMIT_CPU,(10,10));"
        "os.execv(sys.executable,[sys.executable,'-I','-m','seed.hold.decode'])"
    )
    monkeypatch.setattr(D, "CHILD", [sys.executable, "-c", script])
    got = D.decode(buf.getvalue(), "photo")
    assert got.format == "jpeg" and got.jpeg.startswith(b"\xff\xd8")


# ---- 検-098、107 の軽い物


def test_video_start_takes_when_and_where(one):
    _app, ctx, c, pid, _key, t = one
    body = mp4(100)
    sha = hashlib.sha256(body).hexdigest()
    start = {"size": len(body), "sha256": sha, "taken": "2026-11-01T09:08:07", "lat": 34.5, "lon": 134.25}
    up = c.post("/api/video/start", headers=bearer(t), json=start).json()["upload"]
    c.put(f"/api/video/{up}/0", headers=bearer(t), content=body)
    got = c.post(f"/api/video/{up}/done", headers=bearer(t)).json()
    assert got["observation"] == "videos/2026-11-01/090807.mp4"
    side = json.loads((ctx.people.folder(pid) / "videos/2026-11-01/090807.json").read_text())
    assert side == {"taken": "2026-11-01T09:08:07", "lat": 34.5, "lon": 134.25}
    assert RC.where_of({"taken": "nope", "lat": 999, "lon": 1}) == {}


def test_missing_file_for_an_open_person_is_not_closed(one, monkeypatch):
    _app, _ctx, c, _pid, _key, t = one

    def gone(*a, **k):
        raise FileNotFoundError

    monkeypatch.setattr(RC, "_observation", gone)
    r = send_photos(c, t, [jpeg()])
    assert r.status_code == 500 and r.json()["error"] == "store"


def test_usage_is_remembered_and_added(one):
    _app, ctx, c, pid, _key, t = one
    first = ctx.people.usage(pid)
    raw = jpeg(os.urandom(1000))
    send_photos(c, t, [raw])
    assert ctx.people.usage(pid) >= first + len(raw)
    ctx.people._usage[pid] = (0, ctx.people._usage[pid][1])
    assert ctx.people.usage(pid) == 0  # 覚えた値（歩くのは USAGE_WALK ごと）
    ctx.people._usage[pid] = (0, -1e9)
    assert ctx.people.usage(pid) > 0


def test_page_says_backups_go_with_their_days(one):
    _app, _ctx, c, _pid, key, _t = one
    me_login(c, key)
    assert "控えが出来たら、その日数で消えます" in c.get("/me").text
