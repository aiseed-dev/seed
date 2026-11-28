"""預かり（seed hold。設計書 §5.27）を呼ぶ側（client.py）。サーバーは httpx.MockTransport の作り物。"""

import hashlib
import json

import httpx
import pytest

from seed import client
from seed.client import Client, ClientError
from seed.client import is_home as REAL_IS_HOME  # conftest が差し替える前の物

URL = "https://hold.test"
TOKEN = "app-token-0001"


@pytest.fixture
def real_is_home(monkeypatch):
    monkeypatch.setattr(client, "is_home", REAL_IS_HOME)
    client._HOLD.clear()
    client._HOLD_MISS.clear()
    yield
    client._HOLD.clear()
    client._HOLD_MISS.clear()


def counting(answer):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=answer)

    return seen, httpx.MockTransport(handler)


# ---------------------------------------------------------------- 見分け


def test_is_hold_reads_health_once_and_remembers(real_is_home):
    seen, tr = counting({"hold": True, "passkey": True})
    assert client.is_hold(URL + "/", tr)
    assert client.known_hold(URL) and not client.known_home(URL)
    assert not client.is_home(URL, tr)  # 同じ一度の答えで両方を覚える
    assert client.is_hold(URL, tr)
    assert len(seen) == 1 and seen[0].url.path == "/health"
    client.forget_home(URL)  # URL を替えた時は両方を忘れる
    assert not client.known_hold(URL) and not client.known_home(URL)


def test_home_server_is_not_hold(real_is_home):
    _, tr = counting({"ok": True, "home": True})
    assert not client.is_hold(URL, tr)
    assert client.known_home(URL) and not client.known_hold(URL)


def test_unreachable_is_not_hold_and_not_remembered(real_is_home):
    def down(request):
        raise httpx.ConnectError("down")

    assert not client.is_hold(URL, httpx.MockTransport(down))
    assert URL not in client._HOLD


def test_is_hold_never_asks_when_is_home_is_stubbed():
    """conftest の差し替え（is_home は網に出ない）の下では、is_hold も網に出ない。"""
    assert not client.is_hold("https://seed.aiseed.dev")


# ---------------------------------------------------------------- 入る（13）


def test_device_and_login_url():
    d = client.new_device()
    assert len(d) == 64 and all(c in "0123456789abcdef" for c in d)
    assert client.new_device() != d
    url = client.hold_login_url(URL + "/", d)
    assert url == f"{URL}/login?d={hashlib.sha256(d.encode()).hexdigest()}"
    assert d not in url


def test_hold_claim_sends_code_and_device_in_body_only():
    seen, tr = counting({"token": TOKEN, "name": "はなこ", "expires": "2027-01-01"})
    d = client.new_device()
    with Client(URL, "", "ja", transport=tr) as c:
        got = c.hold_claim("1234-5678", d)
    assert got["token"] == TOKEN
    r = seen[0]
    assert r.method == "POST" and r.url.path == "/api/claim" and not r.url.query
    assert json.loads(r.content) == {"code": "12345678", "device": d}
    assert d not in str(r.url) and "authorization" not in r.headers


def test_hold_claim_rejected_and_bad_answer():
    tr = httpx.MockTransport(lambda r: httpx.Response(403, json={"error": "claim_rejected"}))
    with Client(URL, "", "ja", transport=tr) as c, pytest.raises(ClientError) as e:
        c.hold_claim("12345678", "x" * 64)
    assert e.value.word == "claim_rejected"
    _, tr = counting({"name": "はなこ"})
    with Client(URL, "", "ja", transport=tr) as c, pytest.raises(ClientError) as e:
        c.hold_claim("12345678", "x" * 64)
    assert e.value.word == "server_bad_answer"


# ---------------------------------------------------------------- 送る（24、26）


def test_hold_photos_bearer_record_no_reading():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            200,
            json={"observation": "2026-11-28-0900", "files": [{"name": "a.jpg", "sha256": "x", "size": 3}]},
        )

    with Client(URL, "", "ja", transport=httpx.MockTransport(handler), invite=TOKEN) as c:
        got = c.hold_photos([("a.jpg", b"abc")], "- said: きれい")
    assert got["observation"] == "2026-11-28-0900"
    r = seen[0]
    assert r.url.path == "/api/photos" and r.headers["authorization"] == f"Bearer {TOKEN}"
    body = r.content.decode("utf-8", "replace")
    assert 'name="photos"' in body and 'name="record"' in body and "きれい" in body
    assert TOKEN not in str(r.url) and 'name="invite"' not in body


def test_hold_photos_without_files_is_a_bad_answer():
    _, tr = counting({"observation": "x"})
    with Client(URL, "", "ja", transport=tr, invite=TOKEN) as c, pytest.raises(ClientError) as e:
        c.hold_photos([("a.jpg", b"abc")])
    assert e.value.word == "server_bad_answer"


# ---------------------------------------------------------------- 動画（27）


class VideoHold:
    """動画の塊の口の作り物。置いた塊を順に繋ぎ、done で全体の sha256 を返す。"""

    def __init__(self, upload="up_1", tamper=False):
        self.upload, self.tamper = upload, tamper
        self.calls: list[httpx.Request] = []
        self.parts: dict[int, bytes] = {}
        self.start: dict = {}

    def __call__(self, request):
        self.calls.append(request)
        path = request.url.path
        if path == "/api/video/start":
            self.start = json.loads(request.content)
            return httpx.Response(200, json={"upload": self.upload})
        if request.method == "PUT":
            n = int(path.rsplit("/", 1)[1])
            self.parts[n] = request.content
            return httpx.Response(200, json={"ok": True})
        if path.endswith("/done"):
            whole = b"".join(self.parts[i] for i in sorted(self.parts))
            if self.tamper:
                whole += b"!"
            return httpx.Response(
                200,
                json={"observation": "v-1", "sha256": hashlib.sha256(whole).hexdigest(), "size": len(whole)},
            )
        return httpx.Response(404, json={"error": "not_found"})


def test_hold_chunk_is_under_100_mb():
    assert 0 < client.HOLD_CHUNK < 100 * 1000 * 1000


def test_hold_video_chunks_and_whole_sha256(tmp_path, monkeypatch):
    monkeypatch.setattr(client, "HOLD_CHUNK", 10)
    data = bytes(range(35))
    f = tmp_path / "v.mp4"
    f.write_bytes(data)
    hold = VideoHold()
    with Client(URL, "", "ja", transport=httpx.MockTransport(hold), invite=TOKEN) as c:
        got = c.hold_video(f)
    assert got["observation"] == "v-1"
    assert hold.start == {"size": 35, "sha256": hashlib.sha256(data).hexdigest()}
    puts = [r for r in hold.calls if r.method == "PUT"]
    assert [r.url.path for r in puts] == [f"/api/video/up_1/{n}" for n in range(4)]
    assert all(len(r.content) <= 10 for r in puts)
    assert all(r.headers["authorization"] == f"Bearer {TOKEN}" for r in hold.calls)


def test_hold_video_mismatch(tmp_path):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"video")
    with (
        Client(URL, "", "ja", transport=httpx.MockTransport(VideoHold(tamper=True)), invite=TOKEN) as c,
        pytest.raises(ClientError) as e,
    ):
        c.hold_video(f)
    assert e.value.word == "hold_video_mismatch"


def test_hold_video_bad_upload_name(tmp_path):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"video")
    hold = VideoHold(upload="../../me/delete")
    with (
        Client(URL, "", "ja", transport=httpx.MockTransport(hold), invite=TOKEN) as c,
        pytest.raises(ClientError) as e,
    ):
        c.hold_video(f)
    assert e.value.word == "server_bad_answer"
    assert not any(r.method == "PUT" for r in hold.calls)


def test_video_goes_to_chunks_only_on_a_hold(tmp_path, monkeypatch):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"video")
    hold = VideoHold()
    monkeypatch.setitem(client._HOLD, URL, True)
    with Client(URL, "", "ja", transport=httpx.MockTransport(hold), invite=TOKEN) as c:
        assert c.video(f, {"lat": 1.0}) == "v-1"
    assert hold.calls[0].url.path == "/api/video/start"
    # 家のサーバー（預かりでない）は今まで通り POST /api/video 一本
    seen, tr = counting({"path": "videos/x.mp4"})
    monkeypatch.setitem(client._HOLD, URL, False)
    with Client(URL, "", "ja", transport=tr, invite="483271") as c:
        assert c.video(f) == "videos/x.mp4"
    assert [r.url.path for r in seen] == ["/api/video"] and seen[0].headers["x-seed-invite"] == "483271"


def test_connect_window_uses_the_app_token():
    seen, tr = counting({"open": True})
    with Client(URL, "", "ja", transport=tr, invite=TOKEN) as c:
        c.connect_window()
    assert seen[0].method == "POST" and seen[0].url.path == "/api/connect-window"
    assert seen[0].headers["authorization"] == f"Bearer {TOKEN}"


# ---------------------------------------------------------------- 検-093、095、098


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://hold.example", True),
        ("http://127.0.0.1:8880", True),
        ("http://localhost:8880", True),
        ("http://[::1]:8880", True),
        ("http://hold.example", False),
        ("http://192.168.1.5:8800", False),
        ("http://localhost.example", False),
        ("ftp://hold.example", False),
        ("https://", False),
    ],
)
def test_hold_url_ok(url, ok):
    assert client.hold_url_ok(url) is ok


def test_nothing_goes_to_a_plain_http_hold(tmp_path):
    seen, tr = counting({"token": TOKEN, "files": []})
    f = tmp_path / "v.mp4"
    f.write_bytes(b"video")
    with Client("http://hold.example", "", "ja", transport=tr, invite=TOKEN) as c:
        for call in (
            lambda: c.hold_claim("12345678", "d" * 64),
            lambda: c.hold_photos([("a.jpg", b"abc")]),
            lambda: c.hold_video(f),
            c.connect_window,
        ):
            with pytest.raises(ClientError) as e:
                call()
            assert e.value.word == "hold_not_https"
    assert seen == []  # 何も送らない


def test_login_mark():
    d = hashlib.sha256(b"x").hexdigest()
    assert client.login_mark(d) == f"{d[0:2]}-{d[2:4]}-{d[4:6]}".upper()
    assert client.login_mark("a1b2c3" + "0" * 58) == "A1-B2-C3"


def test_unreachable_is_remembered_for_a_while(real_is_home, monkeypatch):
    calls = []

    def down(request):
        calls.append(request)
        raise httpx.ConnectError("down")

    tr = httpx.MockTransport(down)
    now = [1000.0]
    monkeypatch.setattr(client.time, "monotonic", lambda: now[0])
    assert not client.is_hold(URL, tr)
    assert not client.is_hold(URL, tr)  # 写真ごとに聞き直さない
    assert len(calls) == 1
    now[0] += client.HOLD_MISS_S + 1
    assert not client.is_hold(URL, tr)
    assert len(calls) == 2
    client.forget_home(URL)  # URL を替えた時は、届かなかった覚えも消す
    assert URL not in client._HOLD_MISS


def test_video_start_carries_taken_and_place_only_when_well_formed(tmp_path):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"video")
    for where, want in [
        (
            {"taken": "2026-11-07T18:00:00", "lat": 34.1, "lon": 134.5, "accuracy": 5, "sent": "x"},
            {"taken": "2026-11-07T18:00:00", "lat": 34.1, "lon": 134.5},
        ),
        ({"taken": "2026-11-07 18:00", "lat": 91.0, "lon": 134.5}, {}),
        ({"lat": True, "lon": 1.0}, {}),
        ({"lat": float("nan"), "lon": 1.0, "taken": 5}, {}),
        (None, {}),
    ]:
        hold = VideoHold()
        with Client(URL, "", "ja", transport=httpx.MockTransport(hold), invite=TOKEN) as c:
            c.hold_video(f, where)
        assert {k: v for k, v in hold.start.items() if k not in ("size", "sha256")} == want


def test_hold_401_token_word():
    tr = httpx.MockTransport(lambda r: httpx.Response(401, json={"error": "token", "detail": ["x"]}))
    with Client(URL, "", "ja", transport=tr, invite=TOKEN) as c, pytest.raises(ClientError) as e:
        c.connect_window()
    assert e.value.word == "hold_token" and e.value.status == 401


def test_hold_photos_observation_field_only_when_given():
    seen, tr = counting({"observation": "o1", "files": []})
    with Client(URL, "", "ja", transport=tr, invite=TOKEN) as c:
        c.hold_photos([("a.jpg", b"abc")])
        c.hold_photos([("b.jpg", b"def")], None, "2026-11-05-142107")
    assert b'name="observation"' not in seen[0].content
    assert b'name="observation"\r\n\r\n2026-11-05-142107' in seen[1].content
