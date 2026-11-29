"""アプリから預かり（seed hold。設計書 §5.27 の 13、24、26、27）へ。Flet の page は偽物、預かりは httpx の作り物。"""

import asyncio
import datetime as dt
import hashlib
import json
import tomllib

import flet as ft
import httpx
import pytest
from test_app import App, FakePage, texts
from test_photos import make_jpeg

from seed import client
from seed import settings as settings_mod
from seed.app import capture, hold_link, talk
from seed.app import main as app_main
from seed.client import is_home as REAL_IS_HOME

URL = "https://hold.test"
TOKEN = "app-token-from-hold-0001"
CODE = "12345678"


def run(coro):
    return asyncio.run(coro)


class Hold:
    """預かりの口の作り物。calls に要求が溜まる。"""

    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.d: str | None = None  # /login?d= の値（頁で入った時に結ぶ）
        self.tamper = False  # 写真の答えの sha256 を違えて返す
        self.down = False  # 写真の口が届かない
        self.parts: dict[int, bytes] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path
        if path == "/health":
            return httpx.Response(200, json={"hold": True, "passkey": True})
        if path == "/api/claim":
            body = json.loads(request.content)
            ok = body.get("code") == CODE and hashlib.sha256(body["device"].encode()).hexdigest() == self.d
            if not ok:
                return httpx.Response(403, json={"error": "claim_rejected"})
            return httpx.Response(200, json={"token": TOKEN, "name": "はなこ", "expires": "2027-01-01"})
        if path in ("/api/read", "/api/talk", "/api/passkey/claim"):
            return httpx.Response(404, json={"error": "not_found"})
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"error": "token", "detail": ["アプリから入り直してください。"]})
        if path == "/api/photos":
            if self.down:
                raise httpx.ConnectError("down")
            files = []
            for part in request.content.split(b"\r\n--")[:-1]:
                head, _, data = part.partition(b"\r\n\r\n")
                if b'name="photos"' in head:
                    digest = hashlib.sha256(data).hexdigest()
                    files.append(
                        {"name": "x.jpg", "sha256": "0" * 64 if self.tamper else digest, "size": len(data)}
                    )
            return httpx.Response(200, json={"observation": "2026-11-05-142107", "files": files})
        if path == "/api/video/start":
            self.start = json.loads(request.content)
            return httpx.Response(200, json={"upload": "up1"})
        if request.method == "PUT" and path.startswith("/api/video/up1/"):
            self.parts[int(path.rsplit("/", 1)[1])] = request.content
            return httpx.Response(200, json={"ok": True})
        if path == "/api/video/up1/done":
            whole = b"".join(self.parts[i] for i in sorted(self.parts))
            return httpx.Response(
                200,
                json={"observation": "v1", "sha256": hashlib.sha256(whole).hexdigest(), "size": len(whole)},
            )
        if path == "/api/connect-window":
            return httpx.Response(200, json={"open": True})
        return httpx.Response(404, json={"error": "not_found"})

    def paths(self) -> list[str]:
        return [r.url.path for r in self.calls]


@pytest.fixture(autouse=True)
def no_lookup(monkeypatch):
    """土地の照会は網に出るので呼ばない（test_app と同じ）。"""
    from seed import lookup as L

    monkeypatch.setattr(L, "available", lambda: False)


@pytest.fixture
def hold(monkeypatch):
    h = Hold()
    real = client.Client

    def factory(url, token, lang="en", **kw):
        kw.pop("transport", None)
        return real(url, token, lang, transport=httpx.MockTransport(h), **kw)

    monkeypatch.setattr(client, "Client", factory)
    monkeypatch.setattr(app_main, "Client", factory)  # app.client() が使う名
    monkeypatch.setattr(client, "is_home", REAL_IS_HOME)
    client._HOLD.clear()
    client._HOLD_MISS.clear()
    yield h
    client._HOLD.clear()
    client._HOLD_MISS.clear()


@pytest.fixture
def app(seedfolder):
    a = App(FakePage(), str(seedfolder))
    a.lang = "ja"
    a.settings.server_url = URL
    a.page.queued = []
    a.page.run_task = lambda fn, *args: a.page.queued.append((fn, args))
    return a


def said(app) -> list[str]:
    return [str(i.get("text") or "") for i in app.state.get("talk", [])]


def creds(path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def sign_in(app, hold) -> str:
    """頁を開く（乱数を作る）→ 預かりの頁で入った事にする（d を結ぶ）。乱数を返す。"""
    url = run(hold_link.open_login(app))
    device = hold_link.device_of(app)
    hold.d = url.split("d=", 1)[1]
    return device


# ---------------------------------------------------------------- 入る（13）


def test_login_url_has_only_the_digest_and_claim_sends_the_device(app, hold, credentials_in_tmp):
    device = sign_in(app, hold)
    assert len(device) == 64
    assert creds(credentials_in_tmp)["hold_device"] == device  # 秘密の置き場（600）に
    assert oct(credentials_in_tmp.stat().st_mode & 0o777) == "0o600"
    msg = said(app)[-1]
    assert f"/login?d={hashlib.sha256(device.encode()).hexdigest()}" in msg and device not in msg

    app.state["await_invite"] = True
    run(talk.take_invite(app, CODE))
    assert app.settings.invite == TOKEN
    claims = [r for r in hold.calls if r.url.path == "/api/claim"]
    assert len(claims) == 1 and json.loads(claims[0].content) == {"code": CODE, "device": device}
    assert all(device not in str(r.url) for r in hold.calls)  # 乱数そのものは番地に出ない
    assert [r for r in hold.calls if device.encode() in r.content] == claims  # claim の本文だけ
    # 使ったら捨てる
    assert hold_link.device_of(app) == ""
    assert "hold_device" not in creds(credentials_in_tmp)
    assert device not in credentials_in_tmp.read_text(encoding="utf-8")
    assert "/api/read" not in hold.paths()  # 入った後に読みに行かない
    assert not any(TOKEN in t or device in t for t in said(app))


def test_wrong_code_keeps_the_device_and_stores_nothing(app, hold):
    device = sign_in(app, hold)
    run(talk.take_invite(app, "87654321"))
    assert not app.settings.invite
    assert hold_link.device_of(app) == device  # 同じ頁の 8 桁を打ち直せる
    assert said(app)[-1] == app.t("claim_rejected")


def test_claim_without_signing_in_first(app, hold):
    run(talk.take_invite(app, CODE))
    assert not app.settings.invite
    assert "/api/claim" not in hold.paths() and "/api/passkey/claim" not in hold.paths()
    assert said(app)[-1] == app.t("hold_no_device")


def test_settings_form_claims_on_a_hold(app, hold):
    assert client.is_hold(URL)
    device = sign_in(app, hold)
    app.show_settings()
    dlg = app.page.dialogs[-1]
    assert app.t("hold_login_button") in texts(dlg.content)
    _url, invite, _key = [c for c in dlg.content.controls if isinstance(c, ft.TextField)]
    invite.value = CODE
    run(dlg.actions[-1].on_click(None))  # 保存（閉じ終わってから作り直す）
    fn, args = next(q for q in app.page.queued if q[0].__name__ == "save_claim")
    run(fn(*args))
    assert app.settings.invite == TOKEN and hold_link.device_of(app) == ""
    assert json.loads(next(r for r in hold.calls if r.url.path == "/api/claim").content)["device"] == device


def test_changing_the_server_to_a_hold_opens_the_login(app, hold):
    app.settings.server_url = "https://seed.example"
    app.show_settings()
    dlg = app.page.dialogs[-1]
    url, _invite, _key = [c for c in dlg.content.controls if isinstance(c, ft.TextField)]
    url.value = URL
    run(dlg.actions[-1].on_click(None))  # 保存（閉じ終わってから作り直す）
    fn, args = next(q for q in app.page.queued if q[0].__name__ == "server_changed")
    run(fn(*args))
    assert hold_link.device_of(app) and "/login?d=" in said(app)[-1]


def test_public_seed_claim_is_unchanged(app, monkeypatch):
    """預かりでないサーバーには、乱数が在っても今まで通り /api/passkey/claim に 8 桁だけ。"""
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path == "/health":
            return httpx.Response(200, json={"ok": True, "passkey": True})
        return httpx.Response(200, json={"token": TOKEN, "name": "はなこ", "expires": "2027-01-01"})

    real = client.Client

    def factory(u, t, lang="en", **kw):
        kw.pop("transport", None)
        return real(u, t, lang, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(client, "Client", factory)
    monkeypatch.setattr(client, "is_home", REAL_IS_HOME)
    app.settings.cred_extra["hold_device"] = "f" * 64
    app.settings.server_url = "http://seed.test"
    run(talk.take_invite(app, CODE))
    claims = [r for r in seen if r.method == "POST"]
    assert [r.url.path for r in claims] == ["/api/passkey/claim"] and json.loads(claims[0].content) == {
        "code": CODE
    }
    assert app.settings.invite == TOKEN


# ---------------------------------------------------------------- 送る（24、26）


@pytest.fixture
def signed(app, hold):
    app.settings.invite = TOKEN
    app.settings.read = "server"
    assert client.is_hold(URL)
    return app


def test_photo_is_sent_only_when_the_sha256_matches(signed, hold, tmp_path):
    app = signed
    p = make_jpeg(tmp_path / "in" / "IMG_1.jpg")
    assert run(talk.send(app, "芽が出た", [p])) is True
    posts = [r for r in hold.calls if r.url.path == "/api/photos"]
    assert len(posts) == 1 and "芽が出た".encode() in posts[0].content
    assert "/api/read" not in hold.paths() and "/api/talk" not in hold.paths()
    assert said(app)[-1] == app.t("hold_sent", n=1)
    assert hold_link.unsent(app.folder) == []
    kept = list(app.folder.photos.glob("*/*.jpg"))
    assert len(kept) == 1 and kept[0].read_bytes() == p.read_bytes()  # 元のまま（縮めない）、消さない


def test_mismatch_is_not_sent_and_is_sent_again_next_time(signed, hold, tmp_path):
    app = signed
    hold.tamper = True
    p = make_jpeg(tmp_path / "in" / "IMG_1.jpg")
    run(talk.send(app, "", [p]))
    assert app.t("hold_sent", n=1) not in said(app)
    assert said(app)[-1] == app.t("hold_not_sent", n=1, why=app.t("hold_mismatch"))
    left = hold_link.unsent(app.folder)
    assert len(left) == 1 and left[0]["words"] is False  # 答えは来たので、言葉は送り直さない
    assert (app.folder.root / left[0]["photos"][0]).read_bytes() == p.read_bytes()  # 元は残る

    hold.tamper = False
    q = make_jpeg(tmp_path / "in" / "IMG_2.jpg", taken="2026:11:06 08:00:00")
    run(talk.send(app, "", [q]))
    assert said(app)[-1] == app.t("hold_sent", n=2)  # 前の一枚も送り直した
    assert hold_link.unsent(app.folder) == []


def test_no_answer_keeps_photo_and_words(signed, hold, tmp_path):
    app = signed
    hold.down = True
    p = make_jpeg(tmp_path / "in" / "IMG_1.jpg")
    run(talk.send(app, "雨のあと", [p]))
    left = hold_link.unsent(app.folder)
    assert len(left) == 1 and left[0]["words"] is True
    assert app.t("hold_sent", n=1) not in said(app)
    assert (app.folder.root / left[0]["photos"][0]).is_file()
    hold.down = False
    run(hold_link.send_observation(app, left[0]["obs"], []))
    post = [r for r in hold.calls if r.url.path == "/api/photos"][-1]
    assert "雨のあと".encode() in post.content and hold_link.unsent(app.folder) == []


def test_refused_photo_leaves_the_list_but_stays_on_the_device(signed, hold, tmp_path, monkeypatch):
    app = signed
    p = make_jpeg(tmp_path / "in" / "IMG_1.jpg")
    real = hold.__call__

    def too_large(request):
        if request.url.path == "/api/photos":
            return httpx.Response(413, json={"error": "too_large"})
        return real(request)

    monkeypatch.setattr(Hold, "__call__", lambda self, r: too_large(r))
    run(talk.send(app, "", [p]))
    assert hold_link.unsent(app.folder) == []  # 413 は送り直しても通らないので一覧から外す
    msg = said(app)[-1]
    assert msg.startswith("写真 1 枚は、預かりが受け取りませんでした") and "この端末には残っています" in msg
    kept = list(app.folder.photos.glob("*/*.jpg"))
    assert len(kept) == 1 and kept[0].read_bytes() == p.read_bytes()  # 端末の元は残る


# ---------------------------------------------------------------- 動画（27）


def test_videos_go_to_the_hold_in_chunks(signed, hold, monkeypatch, tmp_path):
    app = signed
    monkeypatch.setenv("SEED_DEVICE_PICTURES", str(tmp_path / "pics"))
    monkeypatch.setattr(client, "HOLD_CHUNK", 8)
    data = bytes(range(30))
    path = capture.keep_video(
        app.folder.root, data, {"lat": 34.0, "lon": 134.0}, dt.datetime(2026, 11, 7, 18, 0, 0)
    )
    run(capture.send_pending_videos(app))
    puts = [r for r in hold.calls if r.method == "PUT"]
    assert len(puts) == 4 and all(len(r.content) <= 8 for r in puts)
    assert hold.start == {
        "size": 30,
        "sha256": hashlib.sha256(data).hexdigest(),
        "taken": "2026-11-07T18:00:00",  # 撮った時と所も添える（検-098 の 2）
        "lat": 34.0,
        "lon": 134.0,
    }
    assert json.loads(path.with_suffix(".json").read_text())["sent"] == "v1"
    assert "/api/video" not in hold.paths()  # 一本で送る家のサーバーの口は呼ばない
    assert path.exists()
    assert toasts(app)[-1] == app.t("hold_video_sent", n=1)
    assert "PC" not in toasts(app)[-1]


def toasts(app) -> list[str]:
    return [str(d.content.value) for d in app.page.dialogs if isinstance(d, ft.SnackBar)]


def test_video_mismatch_is_told_with_the_hold_words(signed, hold, monkeypatch, tmp_path):
    app = signed
    monkeypatch.setenv("SEED_DEVICE_PICTURES", str(tmp_path / "pics"))
    path = capture.keep_video(app.folder.root, b"video", None, dt.datetime(2026, 11, 7, 18, 0, 0))
    real = hold.__call__

    def tampered(request):
        r = real(request)
        if request.url.path.endswith("/done"):
            return httpx.Response(200, json={**r.json(), "sha256": "0" * 64})
        return r

    monkeypatch.setattr(Hold, "__call__", lambda self, r: tampered(r))
    run(capture.send_pending_videos(app))
    assert toasts(app)[-1] == app.t("hold_video_mismatch")
    side = json.loads(path.with_suffix(".json").read_text())
    assert "sent" not in side and "refused" not in side  # 次に送り直す
    assert capture.unsent_videos(app.folder.root) == [path]


def test_video_refused_is_told_with_the_hold_words(signed, hold, monkeypatch, tmp_path):
    app = signed
    monkeypatch.setenv("SEED_DEVICE_PICTURES", str(tmp_path / "pics"))
    path = capture.keep_video(app.folder.root, b"video", None, dt.datetime(2026, 11, 7, 18, 0, 0))
    real = hold.__call__

    def full(request):
        if request.url.path == "/api/video/start":
            return httpx.Response(413, json={"error": "too_large"})
        return real(request)

    monkeypatch.setattr(Hold, "__call__", lambda self, r: full(r))
    run(capture.send_pending_videos(app))
    assert toasts(app)[-1] == app.t("hold_video_refused", n=1, names=path.name)
    assert path.exists()


def test_video_not_sent_is_told_with_the_hold_words(signed, hold, monkeypatch, tmp_path):
    app = signed
    monkeypatch.setenv("SEED_DEVICE_PICTURES", str(tmp_path / "pics"))
    capture.keep_video(app.folder.root, b"video", None, dt.datetime(2026, 11, 7, 18, 0, 0))
    real = hold.__call__

    def down(request):
        if request.url.path.startswith("/api/video"):
            raise httpx.ConnectError("down")
        return real(request)

    monkeypatch.setattr(Hold, "__call__", lambda self, r: down(r))
    run(capture.send_pending_videos(app))
    assert toasts(app)[-1].startswith("動画 1 本を預かりに送れませんでした")


def test_settings_card_says_sending_to_the_hold(app, hold):
    from seed.app import cards

    before = " ".join(texts(cards.frame(app, "settings", cards.settings_card(app))))
    assert app.t("set_hold", url=URL) not in before
    assert client.is_hold(URL)
    words = " ".join(texts(cards.frame(app, "settings", cards.settings_card(app))))
    # まだ入っていない時は「送っています」と言わない（検-098 の 3）
    assert app.t("set_hold", url=URL) not in words and app.t("hold_login_ask") in words
    app.settings.invite = TOKEN
    words = " ".join(texts(cards.frame(app, "settings", cards.settings_card(app))))
    assert app.t("set_hold", url=URL) in words and app.t("set_home", url=URL) not in words


# ---------------------------------------------------------------- 話す（24、15、17）


def test_talk_on_a_hold_never_calls_api_talk(signed, hold, tmp_path):
    app = signed
    run(talk.send(app, "", [make_jpeg(tmp_path / "in" / "IMG_1.jpg")]))
    run(talk.send(app, "今日の様子はどう？", as_example=False))
    assert "/api/talk" not in hold.paths() and "/api/read" not in hold.paths()
    assert app.t("hold_talk") in said(app)[-1]
    words = texts(talk.view(app))
    assert app.t("hold_talk") in words and app.t("hold_connect_button") in words


def test_connect_opens_the_window_and_shows_the_mcp_url(signed, hold):
    app = signed
    run(hold_link.connect(app))
    win = [r for r in hold.calls if r.url.path == "/api/connect-window"]
    assert len(win) == 1 and win[0].method == "POST"
    assert said(app)[-1] == app.t("hold_connect_open", url=f"{URL}/mcp")


def test_talk_card_before_signing_in(app, hold):
    assert client.is_hold(URL)
    words = texts(talk.view(app))
    assert app.t("hold_login_ask") in words and app.t("hold_login_button") in words
    assert app.t("hold_connect_button") not in words


def test_no_card_when_not_a_hold(app):
    words = texts(talk.view(app))
    assert app.t("hold_talk") not in words and app.t("hold_login_ask") not in words


# ---------------------------------------------------------------- 検-092: 一覧を落とさない、動画の 408・409・422


def test_an_observation_added_while_sending_is_not_dropped(signed, hold, tmp_path, monkeypatch):
    app = signed
    other = app.folder.photos / "2026-11-09" / "090000.jpg"
    make_jpeg(other)
    real = hold.__call__

    def meanwhile(request):
        if request.url.path == "/api/photos":  # 送っている最中に、次の観察が一覧に足される
            hold_link.add_unsent(app.folder, "2026-11-09-090000", ["photos/2026-11-09/090000.jpg"])
        return real(request)

    monkeypatch.setattr(Hold, "__call__", lambda self, r: meanwhile(r))
    run(talk.send(app, "", [make_jpeg(tmp_path / "in" / "IMG_1.jpg")]))
    left = hold_link.unsent(app.folder)
    assert [e["obs"] for e in left] == ["2026-11-09-090000"]  # 送れた物だけが外れ、足した物は残る
    assert left[0]["photos"] == ["photos/2026-11-09/090000.jpg"] and left[0]["words"] is True


@pytest.mark.parametrize("status", [408, 409, 422])
def test_video_408_409_422_are_sent_again_not_refused(signed, hold, monkeypatch, tmp_path, status):
    app = signed
    monkeypatch.setenv("SEED_DEVICE_PICTURES", str(tmp_path / "pics"))
    path = capture.keep_video(app.folder.root, b"video", None, dt.datetime(2026, 11, 7, 18, 0, 0))
    real = hold.__call__

    def busy(request):
        if request.url.path == "/api/video/start":
            return httpx.Response(status, json={"error": "busy"})
        return real(request)

    monkeypatch.setattr(Hold, "__call__", lambda self, r: busy(r))
    run(capture.send_pending_videos(app))
    side = json.loads(path.with_suffix(".json").read_text())
    assert "refused" not in side and capture.unsent_videos(app.folder.root) == [path]
    assert toasts(app)[-1].startswith("動画 1 本を預かりに送れませんでした")


# ---------------------------------------------------------------- 検-093: 前の token を送らない、https だけ


def test_changing_the_server_in_the_form_drops_the_old_token(app, hold):
    app.settings.server_url = "https://seed.example"
    app.settings.invite = "old-token-for-seed-example"
    app.show_settings()
    dlg = app.page.dialogs[-1]
    url, _invite, _key = [c for c in dlg.content.controls if isinstance(c, ft.TextField)]
    url.value = URL
    run(dlg.actions[-1].on_click(None))  # 保存（閉じ終わってから作り直す）
    assert app.settings.invite == ""
    fn, args = next(q for q in app.page.queued if q[0].__name__ == "server_changed")
    run(fn(*args))
    assert all(b"old-token" not in r.content and "old-token" not in str(r.headers) for r in hold.calls)


def test_same_save_with_a_new_code_keeps_the_new_code(app, hold):
    app.settings.server_url = "https://seed.example"
    app.settings.invite = "old-token"
    app.show_settings()
    dlg = app.page.dialogs[-1]
    url, invite, _key = [c for c in dlg.content.controls if isinstance(c, ft.TextField)]
    url.value, invite.value = "https://other.example", "new-invite-0001"
    run(dlg.actions[-1].on_click(None))  # 保存（閉じ終わってから作り直す）
    assert app.settings.invite == "new-invite-0001"


def test_typing_a_new_server_in_talk_drops_the_old_token(app):
    app.settings.invite = "old-token"
    app.state["await_server"] = True
    run(talk.take_server(app, "https://other.example"))
    assert app.settings.invite == ""
    app.settings.invite = "kept"
    app.state["await_server"] = True
    run(talk.take_server(app, "https://other.example/"))  # 同じ URL なら残す
    assert app.settings.invite == "kept"


def test_plain_http_hold_gets_no_device_and_no_token(app, hold):
    app.settings.server_url = "http://hold.example"
    assert client.is_hold("http://hold.example")
    assert run(hold_link.open_login(app)) == ""
    assert hold_link.device_of(app) == "" and said(app)[-1] == app.t("hold_not_https")
    app.settings.invite = TOKEN
    app.settings.read = "server"
    hold.calls.clear()
    run(talk.send(app, "", [make_jpeg(app.folder.root.parent / "in" / "IMG_1.jpg")]))
    assert hold.calls == []  # token も写真も送らない
    assert len(hold_link.unsent(app.folder)) == 1


# ---------------------------------------------------------------- 検-095: 頁と同じ印


def test_login_shows_the_same_mark_as_the_page(app, hold):
    url = run(hold_link.open_login(app))
    d = url.split("d=", 1)[1]
    mark = "-".join(d[i : i + 2] for i in (0, 2, 4)).upper()
    assert app.t("hold_login_mark", mark=mark) in said(app)[-1]
    assert client.is_hold(URL)
    assert app.t("hold_login_mark", mark=mark) in texts(talk.view(app))  # 入るまで画面に残る


# ---------------------------------------------------------------- 検-098 の 1: 網に出ない


def test_no_health_for_people_who_do_not_read_on_the_server(app, monkeypatch, tmp_path):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"ok": True})

    real = client.Client

    def factory(u, t, lang="en", **kw):
        kw.pop("transport", None)
        return real(u, t, lang, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(client, "Client", factory)
    monkeypatch.setattr(client, "is_home", REAL_IS_HOME)
    client._HOLD.clear()
    client._HOLD_MISS.clear()
    app.settings.invite = "inv-0001"
    app.settings.anthropic_key = "k" * 30
    app.settings.read = "key"
    assert not run(hold_link.hold_server(app))
    assert not run(talk.home_server(app))
    assert calls == []
    client._HOLD.clear()


# ---------------------------------------------------------------- 検-098 の 3: 期限切れ


def test_expired_token_on_photos_asks_to_sign_in_again(signed, hold, tmp_path):
    app = signed
    app.settings.invite = "expired-token"
    run(talk.send(app, "", [make_jpeg(tmp_path / "in" / "IMG_1.jpg")]))
    assert app.settings.invite == ""
    assert app.t("hold_expired") in said(app)
    assert len(hold_link.unsent(app.folder)) == 1  # 写真は残り、入り直した後に送る
    words = texts(talk.view(app))
    assert app.t("hold_login_button") in words


def test_expired_token_on_connect(signed, hold):
    app = signed
    app.settings.invite = "expired-token"
    run(hold_link.connect(app))
    assert app.settings.invite == "" and said(app)[-1] == app.t("hold_expired")


def test_expired_token_on_video(signed, hold, monkeypatch, tmp_path):
    app = signed
    app.settings.invite = "expired-token"
    monkeypatch.setenv("SEED_DEVICE_PICTURES", str(tmp_path / "pics"))
    path = capture.keep_video(app.folder.root, b"video", None, dt.datetime(2026, 11, 7, 18, 0, 0))
    run(capture.send_pending_videos(app))
    assert toasts(app)[-1] == app.t("hold_expired") and app.settings.invite == ""
    assert capture.unsent_videos(app.folder.root) == [path]


# ---------------------------------------------------------------- 確かめ直しの残り（検-092 の 3、093、110）


def answer(monkeypatch, fn):
    """作り物の預かりの答えを、fn(request, real) に差し替える。"""
    real = Hold.__call__
    monkeypatch.setattr(Hold, "__call__", lambda self, r: fn(r, lambda q: real(self, q)))


# ---------------------------------------------------------------- 検-092 の 3


def test_photo_409_is_sent_again_not_dropped(signed, hold, tmp_path, monkeypatch):
    app = signed
    answer(
        monkeypatch,
        lambda r, real: (
            httpx.Response(409, json={"error": "busy"}) if r.url.path == "/api/photos" else real(r)
        ),
    )
    run(talk.send(app, "", [make_jpeg(tmp_path / "in" / "IMG_1.jpg")]))
    left = hold_link.unsent(app.folder)
    assert len(left) == 1 and left[0]["words"] is True
    assert not any(t.startswith("写真 1 枚は、預かりが受け取りませんでした") for t in said(app))


def test_video_422_is_refused_after_three_tries(signed, hold, monkeypatch, tmp_path):
    app = signed
    monkeypatch.setenv("SEED_DEVICE_PICTURES", str(tmp_path / "pics"))
    path = capture.keep_video(app.folder.root, b"video", None, dt.datetime(2026, 11, 7, 18, 0, 0))
    answer(
        monkeypatch,
        lambda r, real: (
            httpx.Response(422, json={"error": "form"}) if r.url.path == "/api/video/start" else real(r)
        ),
    )
    for n in (1, 2):
        run(capture.send_pending_videos(app))
        side = json.loads(path.with_suffix(".json").read_text())
        assert "refused" not in side and side["tries"] == n
        assert toasts(app)[-1].startswith("動画 1 本を預かりに送れませんでした")
    run(capture.send_pending_videos(app))
    side = json.loads(path.with_suffix(".json").read_text())
    assert side["refused"] == "server_rejected"
    assert toasts(app)[-1] == app.t("hold_video_refused", n=1, names=path.name)
    assert capture.unsent_videos(app.folder.root) == [] and path.exists()


# ---------------------------------------------------------------- 検-093: token と URL の組


def test_invite_is_bound_to_the_url_it_was_set_for(seedfolder, monkeypatch, credentials_in_tmp):
    st = settings_mod.load(seedfolder)
    st.server_url = "https://seed.example"
    st.invite = "tok-for-seed-example"
    st.save()
    assert creds(credentials_in_tmp)["invite_url"] == "https://seed.example"
    assert settings_mod.load(seedfolder).invite == "tok-for-seed-example"  # 同じ URL の間は今まで通り
    monkeypatch.setenv("SEED_SERVER_URL", "https://other.example")
    other = settings_mod.load(seedfolder)
    assert other.invite == "" and other.invite_for("https://seed.example") == "tok-for-seed-example"
    other.override_url = "https://seed.example/"
    assert other.invite == "tok-for-seed-example"
    other.override_url = "http://127.0.0.1:9"  # --server-url
    assert other.invite == ""
    other.save()  # 送らないだけで、消さない
    assert creds(credentials_in_tmp)["invite"] == "tok-for-seed-example"


def test_old_unbound_invite_belongs_to_server_url(seedfolder, monkeypatch, credentials_in_tmp):
    credentials_in_tmp.parent.mkdir(parents=True, exist_ok=True)
    credentials_in_tmp.write_text('invite = "old-0001"\n', encoding="utf-8")
    st = settings_mod.load(seedfolder)
    assert st.invite == "old-0001"  # 組の無い古い形は seed.toml の server_url の物
    monkeypatch.setenv("SEED_SERVER_URL", "https://other.example")
    assert settings_mod.load(seedfolder).invite == ""


def test_app_client_does_not_send_the_token_to_another_server(seedfolder, monkeypatch):
    a = App(FakePage(), str(seedfolder))
    a.settings.server_url = "https://seed.example"
    a.settings.invite = "tok-for-seed-example"
    with a.client() as c:
        assert c.invite == "tok-for-seed-example"
    monkeypatch.setenv("SEED_SERVER_URL", "https://other.example")
    with a.client() as c:
        assert c.invite is None


# ---------------------------------------------------------------- 検-110: 預かりの覚えを端末のファイルに


def restart(seedfolder) -> App:
    """アプリを開き直す（メモリの覚えは消え、端末のファイルだけが残る）。"""
    client._HOLD.clear()
    client._HOLD_MISS.clear()
    a = App(FakePage(), str(seedfolder))
    a.lang = "ja"
    a.page.queued = []
    a.page.run_task = lambda fn, *args: a.page.queued.append((fn, args))
    return a


def test_hold_is_remembered_in_the_device_file(signed, hold, credentials_in_tmp, seedfolder):
    assert run(hold_link.hold_server(signed))
    assert creds(credentials_in_tmp)["hold_url"] == URL
    again = restart(seedfolder)
    again.settings.server_url = URL
    assert not client.known_hold(URL)
    assert hold_link.on_hold(again) and client.known_hold(URL)  # ファイルの覚えでメモリも埋める


def test_photos_are_listed_when_the_network_is_down_after_a_restart(
    signed, hold, seedfolder, tmp_path, monkeypatch
):
    run(hold_link.hold_server(signed))
    signed.settings.save()
    again = restart(seedfolder)
    again.settings.server_url = URL
    again.settings.invite = TOKEN

    def down(r, real):
        raise httpx.ConnectError("down")

    answer(monkeypatch, down)
    run(talk.send(again, "雨", [make_jpeg(tmp_path / "in" / "IMG_1.jpg")]))
    left = hold_link.unsent(again.folder)
    assert len(left) == 1 and left[0]["words"] is True
    assert "/api/read" not in hold.paths()


def test_photos_are_listed_after_the_token_was_dropped_and_sent_after_signing_in(signed, hold, tmp_path):
    app = signed
    hold_link.remember(app)
    hold_link.forget_token(app, TOKEN)  # 401 で消した後
    hold.calls.clear()
    run(talk.send(app, "芽", [make_jpeg(tmp_path / "in" / "IMG_1.jpg")]))
    assert said(app)[-1] == app.t("hold_waiting")
    assert len(hold_link.unsent(app.folder)) == 1 and "/api/photos" not in hold.paths()
    sign_in(app, hold)
    run(talk.take_invite(app, CODE))  # 入り直しが通ったら一度送り直す
    assert app.settings.invite == TOKEN
    post = [r for r in hold.calls if r.url.path == "/api/photos"]
    assert len(post) == 1 and "芽".encode() in post[0].content
    assert hold_link.unsent(app.folder) == [] and said(app)[-1] == app.t("hold_sent", n=1)


def test_photos_are_listed_during_the_ten_minute_miss(app, hold, tmp_path):
    hold_link.remember(app)
    app.settings.invite = TOKEN
    app.settings.read = "server"
    client._HOLD_MISS[URL] = client.time.monotonic()  # 少し前に /health に届かなかった
    run(talk.send(app, "", [make_jpeg(tmp_path / "in" / "IMG_1.jpg")]))
    assert hold_link.unsent(app.folder) == []  # 覚えているので預かりへ送った
    assert "/api/photos" in hold.paths() and "/api/read" not in hold.paths()


def test_remembered_hold_never_sends_eight_digits_to_the_public_claim(app, hold, monkeypatch):
    hold_link.remember(app)

    def down(r, real):
        raise httpx.ConnectError("down")

    answer(monkeypatch, down)
    run(talk.take_invite(app, CODE))
    assert "/api/passkey/claim" not in hold.paths() and "/health" not in hold.paths()
    assert not app.settings.invite and said(app)[-1] == app.t("hold_no_device")


def test_changing_the_url_forgets_the_hold(app, hold, credentials_in_tmp):
    hold_link.remember(app)
    app.state["await_server"] = True
    run(talk.take_server(app, "https://other.example"))
    assert "hold_url" not in creds(credentials_in_tmp) and not hold_link.on_hold(app)


# ---------------------------------------------------------------- 二度目の確かめ直し


def test_video_after_a_restart_goes_to_the_chunks(signed, hold, seedfolder, monkeypatch, tmp_path):
    hold_link.remember(signed)
    signed.settings.save()
    again = restart(seedfolder)
    again.settings.server_url = URL
    again.settings.invite = TOKEN
    monkeypatch.setenv("SEED_DEVICE_PICTURES", str(tmp_path / "pics"))
    capture.keep_video(again.folder.root, b"video", None, dt.datetime(2026, 11, 7, 18, 0, 0))
    run(capture.send_pending_videos(again))
    assert "/api/video/start" in hold.paths() and "/api/video" not in hold.paths()


def test_old_invite_is_moved_to_the_new_form_once(seedfolder, credentials_in_tmp):
    credentials_in_tmp.parent.mkdir(parents=True, exist_ok=True)
    credentials_in_tmp.write_text('invite = "old-0001"\n', encoding="utf-8")
    st = settings_mod.load(seedfolder)
    assert creds(credentials_in_tmp)["invite_url"] == st.server_url
    before = credentials_in_tmp.read_text(encoding="utf-8")
    settings_mod.load(seedfolder)
    assert credentials_in_tmp.read_text(encoding="utf-8") == before


def test_opening_the_login_remembers_the_hold(app, hold, credentials_in_tmp):
    run(hold_link.open_login(app))
    assert creds(credentials_in_tmp)["hold_url"] == URL


@pytest.mark.parametrize("broken", ["{not json", '{"obs": "x"}'])
def test_a_broken_list_is_set_aside_and_a_new_one_starts(app, broken):
    path = hold_link.unsent_path(app.folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(broken, encoding="utf-8")
    assert hold_link.unsent(app.folder) == []
    aside = list(path.parent.glob(".hold-unsent.json.broken-*"))
    assert len(aside) == 1 and aside[0].read_text(encoding="utf-8") == broken  # 中身は残す
    hold_link.add_unsent(app.folder, "obs-1", ["photos/a.jpg"])
    assert hold_link.unsent(app.folder) == [{"obs": "obs-1", "photos": ["photos/a.jpg"], "words": True}]


def test_an_old_401_does_not_drop_a_newer_token(signed, hold, tmp_path, monkeypatch):
    app = signed
    app.settings.invite = "old-token"

    def meanwhile(r, real):
        if r.url.path == "/api/photos":
            app.settings.invite = TOKEN  # 答えを待つ間に入り直した
            return httpx.Response(401, json={"error": "token"})
        return real(r)

    answer(monkeypatch, meanwhile)
    run(talk.send(app, "", [make_jpeg(tmp_path / "in" / "IMG_1.jpg")]))
    assert app.settings.invite == TOKEN and app.t("hold_expired") not in said(app)
    assert len(hold_link.unsent(app.folder)) == 1


def test_real_401_word_asks_to_sign_in_again(signed, hold, tmp_path):
    app = signed
    app.settings.invite = "expired-token"
    run(talk.send(app, "", [make_jpeg(tmp_path / "in" / "IMG_1.jpg")]))
    assert app.t("hold_expired") in said(app)
    assert app.t("hold_token") in said(app)[-1] and "入り直してください" in said(app)[-1]


def photo_parts(request) -> list[bytes]:
    out = []
    for part in request.content.split(b"\r\n--")[:-1]:
        head, _, data = part.partition(b"\r\n\r\n")
        if b'name="photos"' in head:
            out.append(data)
    return out


def test_a_413_bundle_is_split_and_only_the_big_one_is_dropped(signed, hold, tmp_path, monkeypatch):
    app = signed
    small = [make_jpeg(tmp_path / "in" / f"IMG_{i}.jpg", taken=f"2026:11:05 14:2{i}:00") for i in (1, 2)]
    big = make_jpeg(tmp_path / "in" / "IMG_9.jpg", taken="2026:11:05 14:29:00", size=(400, 300))
    limit = max(p.stat().st_size for p in small) + 10

    def capped(r, real):
        if r.url.path == "/api/photos":
            parts = photo_parts(r)
            if len(parts) > 1 or len(parts[0]) > limit:
                return httpx.Response(413, json={"error": "too_large"})
        return real(r)

    answer(monkeypatch, capped)
    run(talk.send(app, "三枚", [*small, big]))
    posts = [r for r in hold.calls if r.url.path == "/api/photos"]
    ok = [r for r in posts if len(photo_parts(r)) == 1 and len(photo_parts(r)[0]) <= limit]
    assert len(ok) == 2 and sum("三枚".encode() in r.content for r in ok) == 1  # 言葉は一度だけ
    assert hold_link.unsent(app.folder) == []
    assert app.t("hold_sent", n=2) in said(app)
    assert any(t.startswith("写真 1 枚は、預かりが受け取りませんでした") for t in said(app))
    assert len(list(app.folder.photos.glob("*/*.jpg"))) == 3  # 端末には三枚とも残る


@pytest.mark.parametrize("status", [409, 503, 507])
def test_a_stuck_head_does_not_stop_the_rest(signed, hold, tmp_path, monkeypatch, status):
    app = signed
    for name in ("090000", "100000"):
        make_jpeg(app.folder.photos / "2026-11-09" / f"{name}.jpg")
        hold_link.add_unsent(app.folder, f"2026-11-09-{name}", [f"photos/2026-11-09/{name}.jpg"])

    def stuck(r, real):
        if r.url.path == "/api/photos" and b'filename="090000.jpg"' in r.content:
            return httpx.Response(status, json={"error": "busy"})
        return real(r)

    answer(monkeypatch, stuck)
    run(hold_link.resend(app))
    assert [e["obs"] for e in hold_link.unsent(app.folder)] == [
        "2026-11-09-090000"
    ]  # 先頭は残り、後ろは送った
    assert app.t("hold_sent", n=1) in said(app)


def test_split_bundles_after_the_first_name_its_observation(signed, hold, tmp_path, monkeypatch):
    app = signed
    shots = [make_jpeg(tmp_path / "in" / f"IMG_{i}.jpg", taken=f"2026:11:05 14:2{i}:00") for i in (1, 2, 3)]

    def capped(r, real):
        if r.url.path == "/api/photos" and len(photo_parts(r)) > 1:
            return httpx.Response(413, json={"error": "too_large"})
        return real(r)

    answer(monkeypatch, capped)
    run(talk.send(app, "", shots))
    ok = [r for r in hold.calls if r.url.path == "/api/photos" and len(photo_parts(r)) == 1]
    assert len(ok) == 3
    assert b'name="observation"' not in ok[0].content  # 初めの束には付けない
    assert all(b'name="observation"\r\n\r\n2026-11-05-142107' in r.content for r in ok[1:])
    assert hold_link.unsent(app.folder) == []


def test_the_list_is_written_through_to_disk_before_it_replaces(app, monkeypatch):
    import os

    events = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(hold_link.os, "fsync", lambda fd: (events.append("fsync"), real_fsync(fd))[1])
    monkeypatch.setattr(
        hold_link.os, "replace", lambda a, b: (events.append("replace"), real_replace(a, b))[1]
    )
    hold_link.add_unsent(app.folder, "obs-1", ["photos/a.jpg"])
    assert events == ["fsync", "replace"]
    assert hold_link.unsent(app.folder)[0]["obs"] == "obs-1"
    assert not list(hold_link.unsent_path(app.folder).parent.glob("*.tmp"))


def test_old_invite_is_moved_even_when_reading_without_create(seedfolder, credentials_in_tmp):
    """seed home・seed mcp の読み方（create=False）でも、在る置き場は一度だけ新しい形に。ほかの欄は変えない。"""
    settings_mod.load(seedfolder)  # 一度作る（seed.toml と credentials.toml）
    credentials_in_tmp.write_text(
        '# 手で書いた\ntoken = "tok-1"\ninvite = "old-0001"\nmeta_key = "m-1"\nextra = "x"\n',
        encoding="utf-8",
    )
    st = settings_mod.load(seedfolder, create=False)
    assert st.invite == "old-0001"
    after = creds(credentials_in_tmp)
    assert after["invite_url"] == st.server_url
    assert {k: v for k, v in after.items() if k != "invite_url"} == {
        "token": "tok-1",
        "invite": "old-0001",
        "meta_key": "m-1",
        "extra": "x",
    }
    assert "# 手で書いた" in credentials_in_tmp.read_text(encoding="utf-8")
    assert oct(credentials_in_tmp.stat().st_mode & 0o777) == "0o600"
    before = credentials_in_tmp.read_text(encoding="utf-8")
    settings_mod.load(seedfolder, create=False)
    assert credentials_in_tmp.read_text(encoding="utf-8") == before  # 一度だけ


def test_reading_without_create_never_makes_a_credentials_file(tmp_path, monkeypatch, credentials_in_tmp):
    folder = tmp_path / "nothing-yet"
    settings_mod.load(folder, create=False)
    assert not credentials_in_tmp.exists()


def test_an_empty_invite_url_line_is_replaced_not_doubled(seedfolder, credentials_in_tmp):
    settings_mod.load(seedfolder)
    credentials_in_tmp.write_text('token = "tok-1"\ninvite = "old-0001"\ninvite_url = ""\n', encoding="utf-8")
    st = settings_mod.load(seedfolder, create=False)
    assert creds(credentials_in_tmp)["invite_url"] == st.server_url
