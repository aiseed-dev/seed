# SPDX-License-Identifier: AGPL-3.0-or-later
"""預かりのサービスの口（設計書 §5.27 の 5、10、13〜15、17、24、26〜30）。A2。"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import re
import secrets
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from softkey import SoftKey, b64u

from seed import records as R
from seed.hold import decode as D
from seed.hold import enrol as E
from seed.hold import receive as RC
from seed.hold.app import COOKIE, create_app
from seed.hold.context import HoldContext
from seed.hold.settings import HoldSettings
from seed.hold.tokens import APP, CONNECTOR
from seed.server import passkey as PK

URL = "https://hold.test"  # TestClient の番地（cookie の Secure のため https）
PUBLIC = "http://localhost:8860"  # 預かりの URL（パスキーの名と元。http なので解く役は子の過程）
GB = 1024**3
JPEG = b"\xff\xd8\xff\xe0" + b"jpeg-body"
TAKEN = dt.datetime(2026, 11, 5, 14, 21, 7)


def jpeg(tag: bytes = b"") -> bytes:
    return JPEG + tag + secrets.token_bytes(8)


def mp4(n: int) -> bytes:
    return b"\x00\x00\x00\x18ftypisom" + secrets.token_bytes(n)


def fake_decode(raw, kind, **kw):
    """解く側の代わり。写真は JPEG の頭だけを見て、決めた時刻と座標を返す。"""
    if kind == "photo" and raw.startswith(b"\xff\xd8\xff"):
        return D.Decoded("jpeg", 40, 20, TAKEN, 34.0512, 134.2534, b"\xff\xd8small")
    if kind == "video" and raw[4:8] == b"ftyp":
        return D.Decoded("mp4", None, None, None, None, None, b"")
    raise D.DecodeError("not_allowed")


def new_key() -> SoftKey:
    return SoftKey(origin=PUBLIC, rp_id="localhost")


def make(tmp_path: Path, **kw) -> tuple:
    root = tmp_path / "hold"
    root.mkdir(exist_ok=True)
    s = HoldSettings(root=root, public_url=PUBLIC, **kw)
    ctx = HoldContext(s, disk_free=lambda: 100 * GB)
    return create_app(ctx=ctx), ctx


@pytest.fixture
def hold(tmp_path, monkeypatch):
    monkeypatch.setattr(RC.D, "decode", fake_decode)
    app, ctx = make(tmp_path)
    with TestClient(app, base_url=URL) as c:
        yield SimpleNamespace(app=app, ctx=ctx, c=c, tmp=tmp_path)


def client(h) -> TestClient:
    return TestClient(h.app, base_url=URL)


def enrol(c: TestClient, ctx, nick: str = "あい") -> tuple[str, SoftKey]:
    """登録用のコードで新しい口座を作る。（人の id、鍵）。"""
    code = E.issue_enrol_code(ctx.settings, nick)
    key = new_key()
    o = c.post("/api/enrol/options", json={"code": code})
    assert o.status_code == 200, o.text
    r = c.post(
        "/api/enrol/verify",
        json={"code": code, "state": o.json()["state"], "credential": key.register(o.json()["options"])},
    )
    assert r.status_code == 200, r.text
    row = PK.find(PK.load(ctx.passkeys_path), b64u(key.cred_id))
    return row["person"], key


def app_token(c: TestClient, key: SoftKey) -> str:
    device = secrets.token_hex(32)
    d = hashlib.sha256(device.encode("ascii")).hexdigest()
    o = c.post("/api/login/options", json={"d": d}).json()
    v = c.post("/api/login/verify", json={"state": o["state"], "credential": key.login(o["options"]), "d": d})
    assert v.status_code == 200, v.text
    t = c.post("/api/claim", json={"code": v.json()["code"], "device": device})
    assert t.status_code == 200, t.text
    return t.json()["token"]


def me_login(c: TestClient, key: SoftKey) -> str:
    """本人の頁に入る（cookie が c に入る）。頁の印を返す。"""
    o = c.post("/api/login/options", json={}).json()
    r = c.post("/api/login/verify", json={"state": o["state"], "credential": key.login(o["options"])})
    assert r.status_code == 200, r.text
    return page_mark(c)


def page_mark(c: TestClient) -> str:
    m = re.search(r'name="seed-page" content="([^"]+)"', c.get("/me").text)
    assert m
    return m.group(1)


def bearer(t: str) -> dict:
    return {"Authorization": f"Bearer {t}"}


def send_photos(c, token, photos, record="- saw: 草が伸びた"):
    files = [("photos", (f"{i}.jpg", p, "image/jpeg")) for i, p in enumerate(photos)]
    return c.post(
        "/api/photos", headers=bearer(token), files=files, data={"record": record, "language": "ja"}
    )


# ---- 見分けと、置かない口


def test_health_and_no_read_or_talk(hold):
    assert hold.c.get("/health").json() == {"hold": True, "passkey": True}
    for path in ("/api/read", "/api/talk"):
        assert hold.c.post(path, json={}).status_code == 404
        assert hold.c.get(path).status_code == 404


# ---- no-store が全部の口に在る（§5.27 の 5）


def test_no_store_on_every_route(hold):
    @hold.app.get("/boom-for-test")
    async def boom():
        raise RuntimeError("x")

    seen = 0
    for route in hold.app.routes:
        path = getattr(route, "path", "")
        methods = getattr(route, "methods", None) or {"GET", "POST"}
        url = re.sub(r"\{n(:[^}]*)?\}", "0", re.sub(r"\{(?!n\b)[^}]+\}", "x", path)) or "/"
        for m in sorted(methods):
            r = hold.c.request(m, url, json={})
            assert r.headers.get("cache-control") == "no-store", (m, url, r.status_code)
            seen += 1
    assert seen > 25
    for m, url in (("GET", "/nothing.zip"), ("DELETE", "/api/photos"), ("GET", "/boom-for-test")):
        assert hold.c.request(m, url).headers.get("cache-control") == "no-store"


# ---- 登録用のコード（§5.27 の 10）


def test_enrol_code_makes_only_a_new_account(hold):
    c, ctx = hold.c, hold.ctx
    first, _key1 = enrol(c, ctx, "あい")
    before = PK.rows(ctx.passkeys_path, person=first)
    assert len(before) == 1

    # 同じコードを、もう一度使う → 断る。どこにも鍵は増えない
    code = E.issue_enrol_code(ctx.settings, "べつ")
    key2 = new_key()
    o = c.post("/api/enrol/options", json={"code": code}).json()
    assert c.post("/api/enrol/options", json={"code": code}).status_code == 200  # やり直しは同じ口座
    r = c.post(
        "/api/enrol/verify",
        json={"code": code, "state": o["state"], "credential": key2.register(o["options"])},
    )
    assert r.status_code == 200
    second = PK.find(PK.load(ctx.passkeys_path), b64u(key2.cred_id))["person"]
    assert second != first  # 新しいコードは新しい口座だけを作る
    assert PK.rows(ctx.passkeys_path, person=first) == before
    people = json.loads(ctx.settings.people_file.read_text())["people"]
    assert len(people) == 2  # やり直しで口座が増えていない

    key3 = new_key()
    o = c.post("/api/enrol/options", json={"code": code})
    assert o.status_code == 403 and o.json()["reason"] == "used"
    assert PK.rows(ctx.passkeys_path, person=first) == before
    assert len(PK.rows(ctx.passkeys_path, person=second)) == 1
    assert key3.user is None

    # 違うコード
    r = c.post("/api/enrol/options", json={"code": "nope"})
    assert r.status_code == 403 and r.json()["reason"] == "unknown"


def test_enrol_page_recommends_a_second_passkey(hold):
    t = hold.c.get("/enrol").text
    assert "二つ目のパスキー" in t and "<script src" not in t
    assert hold.c.get("/enrol").headers["content-security-policy"].startswith("default-src 'none'")


# ---- 受け取りコードは d に結ぶ（§5.27 の 13）


def test_pickup_code_is_bound_to_d(hold):
    c, ctx = hold.c, hold.ctx
    pid, key = enrol(c, ctx)
    device = secrets.token_hex(32)
    d = hashlib.sha256(device.encode("ascii")).hexdigest()
    o = c.post("/api/login/options", json={"d": d}).json()
    v = c.post(
        "/api/login/verify", json={"state": o["state"], "credential": key.login(o["options"]), "d": d}
    ).json()
    other = secrets.token_hex(32)
    r = c.post("/api/claim", json={"code": v["code"], "device": other})
    assert r.status_code == 403 and r.json()["reason"] == "device"
    # 違う乱数では消えない（覗いた人に本人のコードを潰させない）。本物の乱数なら一度だけ替えられる
    r = c.post("/api/claim", json={"code": v["code"], "device": device})
    assert r.status_code == 200 and ctx.tokens.check(r.json()["token"], APP).person == pid
    r = c.post("/api/claim", json={"code": v["code"], "device": device})
    assert r.status_code == 403 and r.json()["reason"] == "unknown"
    t = app_token(c, key)
    info = ctx.tokens.check(t, APP)
    assert info.person == pid
    assert ctx.tokens.check(t, CONNECTOR) is None


def test_login_page_without_d_goes_to_me(hold):
    r = hold.c.get("/login", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/me"
    assert hold.c.get("/login?d=zz").status_code == 400
    page = hold.c.get("/login?d=" + "a1b2c3" + "0" * 58).text
    assert "A1-B2-C3" in page and "アプリに出ている印と同じ時だけ" in page and "人に教えません" in page
    assert hold.c.get("/login?d=" + "a" * 64).status_code == 200


# ---- 受け口（§5.27 の 24、26）


def test_photos_are_kept_as_sent_and_sha_matches_the_disk(hold):
    c, ctx = hold.c, hold.ctx
    pid, key = enrol(c, ctx)
    t = app_token(c, key)
    a, b = jpeg(b"a"), jpeg(b"b")
    r = send_photos(c, t, [a, b])
    assert r.status_code == 200, r.text
    got = r.json()
    folder = ctx.people.folder(pid)
    assert [f["sha256"] for f in got["files"]] == [hashlib.sha256(x).hexdigest() for x in (a, b)]
    for f, raw in zip(got["files"], (a, b), strict=True):
        p = folder / f["name"]
        assert p.read_bytes() == raw and f["size"] == len(raw)
        assert hashlib.sha256(p.read_bytes()).hexdigest() == f["sha256"]
        assert (folder / RC.small_path(f["name"])).read_bytes() == b"\xff\xd8small"
    assert {f["name"] for f in got["files"]} == {
        "photos/2026-11-05/142107.jpg",
        "photos/2026-11-05/142107-1.jpg",
    }
    obs = R.Observation.read(folder / "observations" / f"{got['observation']}.md")
    assert obs.photos and obs.reading == [] and obs.model is None
    assert [(x.key, x.text) for x in obs.record] == [("saw", "草が伸びた")]
    assert obs.location["center"] == [34.0512, 134.2534]
    # 同じ物を送り直しても増えない
    again = send_photos(c, t, [a]).json()
    assert again["files"][0]["name"] == got["files"][0]["name"]


def test_photos_refused_without_app_token_or_with_a_connector_token(hold):
    c, ctx = hold.c, hold.ctx
    pid, _key = enrol(c, ctx)
    conn, _refresh = ctx.tokens.issue_connection(pid, ["read", "write"], "client-x")
    assert send_photos(c, "nope", [jpeg()]).status_code == 401
    assert send_photos(c, conn, [jpeg()]).status_code == 401
    assert c.post("/api/connect-window", headers=bearer(conn)).status_code == 401


def test_photo_not_allowed_leaves_nothing(hold):
    c, ctx = hold.c, hold.ctx
    pid, key = enrol(c, ctx)
    t = app_token(c, key)
    r = send_photos(c, t, [jpeg(), b"GIF89a-not-a-photo"])
    assert r.status_code == 415
    assert not (ctx.people.folder(pid) / "photos").exists()


def test_photos_over_quota_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(RC.D, "decode", fake_decode)
    app, ctx = make(tmp_path, quota_bytes=1000)
    c = TestClient(app, base_url=URL)
    _pid, key = enrol(c, ctx)
    t = app_token(c, key)
    r = send_photos(c, t, [jpeg(secrets.token_bytes(600))])
    assert r.status_code == 507 and r.json()["error"] == "quota"


def test_hold_process_never_opens_photos_with_pillow(tmp_path, monkeypatch):
    """本物の解く側（別の過程）で受ける。この過程の中の Pillow の開く手は落ちる様にしておく。"""
    from PIL import Image
    from test_photos import make_jpeg

    def no_open(*a, **k):
        raise AssertionError("seed hold の過程で写真を開いた")

    monkeypatch.setattr(Image, "open", no_open)
    app, ctx = make(tmp_path)
    c = TestClient(app, base_url=URL)
    pid, key = enrol(c, ctx)
    t = app_token(c, key)
    raw = make_jpeg(tmp_path / "in" / "a.jpg", size=(64, 48)).read_bytes()
    r = send_photos(c, t, [raw])
    assert r.status_code == 200, r.text
    f = r.json()["files"][0]
    assert f["name"] == "photos/2026-11-05/142107.jpg" and f["sha256"] == hashlib.sha256(raw).hexdigest()
    folder = ctx.people.folder(pid)
    assert (folder / f["name"]).read_bytes() == raw
    assert (folder / RC.small_path(f["name"])).read_bytes().startswith(b"\xff\xd8")


# ---- 動画（§5.27 の 27）


def test_video_in_chunks(hold):
    c, ctx = hold.c, hold.ctx
    pid, key = enrol(c, ctx)
    t = app_token(c, key)
    body = mp4(3000)
    sha = hashlib.sha256(body).hexdigest()
    up = c.post("/api/video/start", headers=bearer(t), json={"size": len(body), "sha256": sha}).json()[
        "upload"
    ]
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,128}", up)
    assert c.post(f"/api/video/{up}/done", headers=bearer(t)).status_code == 400  # 塊が無い
    for n, part in enumerate((body[:1000], body[1000:])):
        r = c.put(f"/api/video/{up}/{n}", headers=bearer(t), content=part)
        assert r.status_code == 200, r.text
    r = c.post(f"/api/video/{up}/done", headers=bearer(t))
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["sha256"] == sha and got["size"] == len(body)
    folder = ctx.people.folder(pid)
    assert (folder / got["observation"]).read_bytes() == body
    assert json.loads((folder / got["observation"]).with_suffix(".json").read_text())["taken"]
    assert not any((ctx.settings.tmp_dir / "video" / pid).iterdir())


def test_video_with_wrong_sha_is_refused(hold):
    c, ctx = hold.c, hold.ctx
    pid, key = enrol(c, ctx)
    t = app_token(c, key)
    body = mp4(100)
    up = c.post("/api/video/start", headers=bearer(t), json={"size": len(body), "sha256": "0" * 64}).json()[
        "upload"
    ]
    c.put(f"/api/video/{up}/0", headers=bearer(t), content=body)
    assert c.post(f"/api/video/{up}/done", headers=bearer(t)).status_code == 422
    assert not (ctx.people.folder(pid) / "videos").exists()


def test_video_chunks_count_to_quota_and_are_swept(tmp_path, monkeypatch):
    monkeypatch.setattr(RC.D, "decode", fake_decode)
    app, ctx = make(tmp_path, quota_bytes=5000)
    c = TestClient(app, base_url=URL)
    pid, key = enrol(c, ctx)
    t = app_token(c, key)
    up = c.post("/api/video/start", headers=bearer(t), json={"size": 4000, "sha256": "0" * 64}).json()[
        "upload"
    ]
    assert c.put(f"/api/video/{up}/0", headers=bearer(t), content=b"x" * 3000).status_code == 200
    assert app.state.videos.pending_bytes(pid) == 3000
    r = c.post("/api/video/start", headers=bearer(t), json={"size": 2500, "sha256": "0" * 64})
    assert r.status_code == 507  # 途中の塊も置ける量に数える
    old = ctx.settings.tmp_dir / "video" / pid / up
    os.utime(old, (0, 0))
    app.state.videos.sweep()
    assert not old.exists()
    assert c.put(f"/api/video/{up}/1", headers=bearer(t), content=b"x").status_code == 404


# ---- 本人の頁（§5.27 の 15、17、28〜30）


def test_me_page_cookie_and_page_mark(hold):
    c, ctx = hold.c, hold.ctx
    pid, key = enrol(c, ctx)
    o = c.post("/api/login/options", json={}).json()
    r = c.post("/api/login/verify", json={"state": o["state"], "credential": key.login(o["options"])})
    cookie = r.headers["set-cookie"]
    assert cookie.startswith(f"{COOKIE}=")
    for part in ("Secure", "HttpOnly", "SameSite=strict", "Path=/", "Max-Age=900"):
        assert part.lower() in cookie.lower()
    assert "domain" not in cookie.lower()
    mark = page_mark(c)
    assert c.post("/me/connect").status_code == 403  # 頁の印が無い
    assert c.post("/me/connect", headers={"x-seed-page": "nope"}).status_code == 403
    assert c.post("/me/connect", headers={"x-seed-page": mark}).status_code == 200
    assert ctx.windows.is_open(pid)
    # 物を変える操作は POST だけ
    assert c.get("/me/connect").status_code == 405
    assert c.get("/me/delete").status_code == 405


def test_reauth_window_gates_export_delete_add_and_revoke(hold, monkeypatch):
    c, ctx = hold.c, hold.ctx
    pid, key = enrol(c, ctx)
    mark = me_login(c, key)
    family = None
    _a, _r = ctx.tokens.issue_connection(pid, ["read"], "client-1")
    family = ctx.tokens.connectors(pid)[0]["family"]
    sessions = hold.app.state.sessions
    now = sessions.clock()
    monkeypatch.setattr(sessions, "clock", lambda: now + 301)
    h = {"x-seed-page": mark}
    for path in ("/me/export", "/me/delete", "/me/passkeys", f"/me/connections/{family}/revoke"):
        r = c.post(path, headers=h, json={})
        assert r.status_code == 403 and r.json()["error"] == "reauth", path
    o = c.post("/me/reauth", headers=h, json={}).json()
    r = c.post("/me/reauth", headers=h, json={"state": o["state"], "credential": key.login(o["options"])})
    assert r.status_code == 200
    r = c.post(f"/me/connections/{family}/revoke", headers=h, json={})
    assert r.status_code == 200 and ctx.tokens.connectors(pid) == []


def test_app_token_cannot_reach_me_actions(hold):
    c, ctx = hold.c, hold.ctx
    pid, key = enrol(c, ctx)
    t = app_token(c, key)
    other = client(hold)
    for path in ("/me/export", "/me/delete", "/me/passkeys", "/me/connect", "/me/reauth"):
        r = other.post(path, headers=bearer(t), json={})
        assert r.status_code == 401, path
    assert other.post("/api/connect-window", headers=bearer(t)).status_code == 200
    assert ctx.windows.is_open(pid)


def test_second_passkey_by_the_person(hold):
    c, ctx = hold.c, hold.ctx
    pid, key = enrol(c, ctx)
    mark = me_login(c, key)
    key2 = new_key()
    h = {"x-seed-page": mark}
    o = c.post("/me/passkeys", headers=h, json={}).json()
    assert [x["id"] for x in o["options"]["excludeCredentials"]] == [b64u(key.cred_id)]
    r = c.post(
        "/me/passkeys", headers=h, json={"state": o["state"], "credential": key2.register(o["options"])}
    )
    assert r.status_code == 200, r.text
    assert len(PK.rows(ctx.passkeys_path, person=pid)) == 2
    assert ctx.tokens.check(app_token(client(hold), key2), APP).person == pid


def test_export_streams_regular_files_without_links(hold):
    c, ctx = hold.c, hold.ctx
    pid, key = enrol(c, ctx)
    t = app_token(c, key)
    send_photos(c, t, [jpeg()])
    folder = ctx.people.folder(pid)
    secret = hold.tmp / "outside.txt"
    secret.write_text("外の物")
    os.symlink(secret, folder / "link.txt")
    os.symlink(hold.tmp, folder / "linkdir")
    mark = me_login(c, key)
    r = c.post("/me/export", data={"page": mark})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/zip"
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert "seed/photos/2026-11-05/142107.jpg" in names
    assert not any("link" in n for n in names)
    assert all(n.startswith("seed/") for n in names)
    # 一人に一つ
    assert hold.app.state.exports.claim(pid)
    assert c.post("/me/export", data={"page": mark}).status_code == 409
    hold.app.state.exports.release(pid)


def test_delete_page_says_what_remains(hold):
    c, ctx = hold.c, hold.ctx
    _pid, key = enrol(c, ctx)
    me_login(c, key)
    t = c.get("/me").text
    for w in (
        "持ち出す",
        "すぐに全部が消えます",
        "記録の行",
        "控え",
        "Anthropic",
        "Cloudflare",
        "Claude の側",
    ):
        assert w in t


def test_delete_removes_everything_of_the_person(hold):
    c, ctx = hold.c, hold.ctx
    pid, key = enrol(c, ctx)
    t = app_token(c, key)
    send_photos(c, t, [jpeg()])
    folder = ctx.people.folder(pid)
    mark = me_login(c, key)
    r = c.post("/me/delete", headers={"x-seed-page": mark}, json={})
    assert r.status_code == 200 and r.json() == {"deleted": True}
    assert not folder.exists()
    assert ctx.people.get(pid)["state"] == "deleted"
    assert PK.rows(ctx.passkeys_path, person=pid) == []
    assert send_photos(c, t, [jpeg()]).status_code == 401
    assert "パスキーで入る" in c.get("/me").text


def test_suspended_account_can_do_nothing(hold):
    c, ctx = hold.c, hold.ctx
    pid, key = enrol(c, ctx)
    t = app_token(c, key)
    mark = me_login(c, key)
    ctx.people.suspend(pid)
    assert send_photos(c, t, [jpeg()]).status_code == 401
    assert c.post("/api/connect-window", headers=bearer(t)).status_code == 401
    assert (
        c.post("/api/video/start", headers=bearer(t), json={"size": 10, "sha256": "0" * 64}).status_code
        == 401
    )
    assert c.post("/me/connect", headers={"x-seed-page": mark}).status_code == 401
    assert "パスキーで入る" in c.get("/me").text
    o = c.post("/api/login/options", json={}).json()
    r = c.post("/api/login/verify", json={"state": o["state"], "credential": key.login(o["options"])})
    assert r.status_code == 403 and r.json()["reason"] == "suspended"
    ctx.people.unsuspend(pid)
    assert send_photos(c, t, [jpeg()]).status_code == 200


def test_body_limit_per_route(hold):
    r = hold.c.post(
        "/api/claim", content=b"{" + b" " * 5000 + b"}", headers={"content-type": "application/json"}
    )
    assert r.status_code == 413 and r.headers["cache-control"] == "no-store"


def test_tool_rows_come_from_the_audit_by_person(tmp_path, monkeypatch):
    k = tmp_path / "log-key"
    k.write_bytes(os.urandom(32))
    os.chmod(k, 0o600)
    monkeypatch.setenv("KAGI_LOG_KEY_FILE", str(k))
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.setattr(RC.D, "decode", fake_decode)
    app, ctx = make(tmp_path, audit=tmp_path / "audit.log")
    c1, c2 = TestClient(app, base_url=URL), TestClient(app, base_url=URL)
    _a, ka = enrol(c1, ctx, "あ")
    b, kb = enrol(c2, ctx, "び")
    ta = app_token(c1, ka)
    send_photos(c1, ta, [jpeg()])
    ctx.audit(b, "mcp.read", "")  # B の道具の行の形
    me_login(c1, ka)
    me_login(c2, kb)
    pa, pb = c1.get("/me").text, c2.get("/me").text
    assert "receive.photos" in pa and "mcp.read" not in pa
    assert "mcp.read" in pb and "receive.photos" not in pb
    log = (tmp_path / "audit.log").read_text()
    assert ta not in log and "草が伸びた" not in log and "34.05" not in log
