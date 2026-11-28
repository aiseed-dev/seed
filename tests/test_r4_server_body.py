# SPDX-License-Identifier: AGPL-3.0-or-later
"""本文を型で受ける口の上限（検-058）と、途中で止めた本文の時間切れ（検-065）。

口は開けずに、ASGI に直に送る（塊を一つずつ渡し、いくつ読まれたかを数える）。止まる形の試しは時間の上限を付ける。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_server import TOKEN, public_md

from seed import lookup as L
from seed import records as R
from seed.server import body as B  # 本文の時間の値は body.py に移した
from seed.server import connect as C
from seed.server import gate
from seed.server import main as M
from seed.server.main import create_app
from seed.server.settings import Settings

INVITE = "inv-test-code-1234"
KB = 1024


@pytest.fixture(autouse=True)
def no_lookup(monkeypatch):
    monkeypatch.setattr(L, "_load", lambda: None)
    L.clear_cache()
    yield
    L.clear_cache()


def settings(tmp_path: Path, **kw) -> Settings:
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
        tokens_path=tmp_path / "gate" / "tokens.json",
        open=False,
        publish_review=False,
        **kw,
    )


@pytest.fixture
def app(tmp_path):
    return create_app(settings(tmp_path))


class Sent:
    def __init__(self, status: int, body: bytes, read: int) -> None:
        self.status, self.body, self.read = status, body, read

    def json(self) -> dict:
        return json.loads(self.body)


def call(app, method, path, chunks, headers=None, stall=False, wait=5.0, gap=0.0) -> Sent:
    """ASGI に直に送る。chunks を一つずつ、gap 秒ずつ空けて渡す。stall なら最後の塊の後に何も来ない（途中で止めた本文）。

    read はアプリが受け取った塊の数。wait 秒で答えが無ければ TimeoutError（止まったままの形）。
    """
    items = list(chunks)
    got = [0]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode(), str(v).encode()) for k, v in (headers or {}).items()],
        "client": ("203.0.113.9", 40000),
        "server": ("testserver", 80),
    }

    async def receive():
        if got[0] < len(items):
            if gap:
                await asyncio.sleep(gap)
            i = got[0]
            got[0] += 1
            return {"type": "http.request", "body": items[i], "more_body": stall or i < len(items) - 1}
        await asyncio.sleep(3600)  # 何も来ない

    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    async def run():
        await asyncio.wait_for(app(scope, receive, send), wait)

    asyncio.run(run())
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return Sent(status, body, got[0])


# ---- 検-058 上限


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/api/connect"),
        ("DELETE", "/api/publish/abc"),
        ("POST", "/api/admin/tokens"),
        ("POST", "/api/admin/tokens/revoke"),
        ("POST", "/api/admin/pause"),
        ("POST", "/api/admin/pending/abc/return"),
    ],
)
def test_typed_bodies_stop_at_the_limit_without_content_length(app, method, path):
    """Content-Length の無い本文を 1 KB ずつ 1000 塊。上限の所で 413 になり、残りは読まない（前は全部読んだ）。"""
    r = call(app, method, path, [b"x" * KB] * 1000)
    assert r.status == 413, r.body
    assert r.json()["error"] == "too_large"
    assert r.read <= M.CONNECT_BODY_MAX // KB + 2


@pytest.mark.parametrize(
    "method,path", [("POST", "/api/connect"), ("DELETE", "/api/publish/abc"), ("POST", "/api/admin/pause")]
)
def test_declared_length_over_the_limit_is_refused_before_reading(app, method, path):
    r = call(app, method, path, [b"{}"], headers={"content-length": 10 * KB * KB})
    assert r.status == 413 and r.read == 0


def test_admin_body_is_refused_before_the_token_is_looked_at(app):
    """管理の口は token 無しでも、上限を超える本文は 413（前は全部読んでから 422）。"""
    r = call(app, "POST", "/api/admin/pause", [b"x" * KB] * 50)
    assert r.status == 413 and r.read <= M.SMALL_BODY_MAX // KB + 2


def test_a_full_word_still_fits(tmp_path):
    """一言の上限の言葉（4 バイトの字を \\uXXXX の対で書いた形）と、上限の呼び名でも、層では断らない。"""
    c = TestClient(create_app(settings(tmp_path)))
    r = c.post("/api/publish", json={"token": TOKEN, "markdown": public_md(id_="r-1"), "invite": INVITE})
    assert r.status_code == 200, r.text
    body = {"to": "r-1", "from": "𠀀" * C.NAME_MAX, "word": "𠀀" * R.WORD_MAX, "invite": INVITE}
    raw = json.dumps(body).encode()  # ensure_ascii: 一字が 12 バイト
    assert len(raw) > 2 * KB
    r = c.post("/api/connect", content=raw, headers={"content-type": "application/json"})
    assert r.status_code == 200, r.text


def test_self_counted_routes_keep_their_limits(app):
    """自分で数える口は、層の表に入れない（公開は今の上限まで受ける）。"""
    assert M.body_limit("POST", "/api/publish") is None
    assert M.body_limit("POST", "/api/lookup") is None
    assert M.body_limit("POST", "/api/talk") is None
    assert M.body_limit("POST", "/api/passkey/claim") is None
    assert M.body_limit("GET", "/api/connect") is None
    assert (M.body_limit("POST", "/api/admin/pending/x/approve") or 0) >= M.SHA_BODY_MAX
    big = json.dumps({"token": TOKEN, "markdown": "x" * (64 * KB), "invite": INVITE}).encode()
    r = call(app, "POST", "/api/publish", [big[i : i + KB] for i in range(0, len(big), KB)])
    assert r.status != 413


def test_422_does_not_echo_the_body(app):
    """形の違う本文の 422 に、送った値が入らない（公開の口と同じ形: type、loc、msg）。"""
    mark = "MARK-" + "q" * 1000
    raw = json.dumps({"token": [mark], "invite": INVITE}).encode()
    r = call(app, "DELETE", "/api/publish/abc", [raw], headers={"content-type": "application/json"})
    assert r.status == 422
    assert b"MARK-" not in r.body
    detail = r.json()["detail"]
    assert detail and all("input" not in e and "url" not in e for e in detail)
    assert detail[0]["loc"][-1] == "token"


def test_422_shape_for_admin_and_connect(tmp_path):
    c = TestClient(create_app(settings(tmp_path)))
    admin = gate.add(tmp_path / "gate" / "tokens.json", "うごかす", ["admin"], 7)
    r = c.post(
        "/api/admin/pause", headers={"x-seed-invite": admin}, json={"paused": {"secret-ish": "Z" * 50}}
    )
    assert r.status_code == 422 and "Z" * 50 not in r.text
    r = c.post("/api/connect", json={"to": "x", "word": ["SENT-WORD"]})
    assert r.status_code == 422 and "SENT-WORD" not in r.text


# ---- 検-065 途中で止めた本文


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(B, "BODY_WAIT", 0.3, raising=False)


def test_layer_answers_408_when_the_body_stops(app, quick):
    r = call(app, "POST", "/api/connect", [b'{"to": "r-1", '], stall=True)
    assert r.status == 408 and r.json()["error"] == "timeout"


@pytest.mark.parametrize(
    "path,first,headers",
    [
        ("/api/lookup", b'{"lat": 34.', {"content-type": "application/json"}),
        ("/api/publish", b'{"token": "', {"content-type": "application/json"}),
        ("/api/talk", b'{"messages": [', {"content-type": "application/json"}),
        (
            "/api/read",
            b"--b\r\nContent-Disposition: form-data; ",
            {"content-type": "multipart/form-data; boundary=b"},
        ),
    ],
)
def test_self_counted_routes_answer_408_when_the_body_stops(app, quick, path, first, headers):
    r = call(app, "POST", path, [first], headers=headers, stall=True)
    assert r.status == 408 and r.json()["error"] == "timeout"


def test_admin_approve_answers_408_when_the_body_stops(tmp_path, quick):
    a = create_app(settings(tmp_path))
    admin = gate.add(tmp_path / "gate" / "tokens.json", "うごかす", ["admin"], 7)
    r = call(
        a, "POST", "/api/admin/pending/x/approve", [b'{"sha'], headers={"x-seed-invite": admin}, stall=True
    )
    assert r.status == 408


def test_a_slow_but_moving_body_is_not_cut(app, monkeypatch):
    """塊ごとの時間切れなので、遅くても次の塊が来ていれば読み続ける。"""
    monkeypatch.setattr(B, "BODY_WAIT", 0.5)
    raw = json.dumps({"lat": 34.07, "lon": 134.55}).encode()
    parts = [raw[i : i + 8] for i in range(0, len(raw), 8)]
    assert len(parts) >= 4  # 全部で 0.5 秒より長くかかる
    r = call(app, "POST", "/api/lookup", parts, headers={"x-seed-invite": INVITE}, gap=0.2)
    assert r.status == 200, r.body
    words = json.dumps({"to": "nothing-here", "word": "やあ", "invite": INVITE}).encode()
    parts = [words[i : i + 8] for i in range(0, len(words), 8)]
    r = call(app, "POST", "/api/connect", parts, headers={"content-type": "application/json"}, gap=0.2)
    assert r.status == 404, r.body  # 層を通って、口まで届いた
