# SPDX-License-Identifier: AGPL-3.0-or-later
"""検査の残り（五回目）: 少しずつ送り続ける本文（検-065）、公開の文の細かい座標の書き方（検-062 の 9）、
Windows の別の盤の写真のフォルダー（検-068）。

本文の試しは口を開けずに ASGI に直に送る（test_r4_server_body の call）。止まらない形には時間の上限を付ける。
"""

from __future__ import annotations

import asyncio
import json
import os
import time

import pytest
from test_r4_server_body import INVITE, call, settings

from seed import local
from seed import lookup as L
from seed.records import Line, Public
from seed.server import body as B  # 本文の時間の値は body.py に移した
from seed.server import main as M
from seed.server.main import create_app


@pytest.fixture(autouse=True)
def no_lookup(monkeypatch):
    monkeypatch.setattr(L, "_load", lambda: None)
    L.clear_cache()
    yield
    L.clear_cache()


@pytest.fixture
def app(tmp_path):
    return create_app(settings(tmp_path))


# ---- 検-065 少しずつ送り続ける本文


@pytest.fixture
def short_total(monkeypatch):
    """塊ごとの待ちは 0.5 秒、全部を受ける時間は 1 秒（どの口の上限でも下限の 1 秒になる速さ）。"""
    monkeypatch.setattr(B, "BODY_WAIT", 0.5)
    monkeypatch.setattr(B, "BODY_TOTAL_MIN", 1.0)
    monkeypatch.setattr(B, "BODY_RATE_MIN", 1 << 40)


def test_body_total_follows_the_route_limit():
    """数 KB の口は 20 秒。大きい口は上限のバイトを最も遅い速さで送り切れる秒（写真、話すは数分）。"""
    for n in (M.SMALL_BODY_MAX, M.CONNECT_BODY_MAX, M.LOOKUP_BODY_MAX, M.SHA_BODY_MAX):
        assert M.body_total(n) == M.BODY_TOTAL_MIN == 20.0
    for n in (M.BODY_MAX, M.TALK_BODY_MAX, M.PUBLISH_BODY_MAX):
        assert 60 < M.body_total(n) < 20 * 60
    assert M.body_total(M.TALK_BODY_MAX) == M.TALK_BODY_MAX / M.BODY_RATE_MIN


def _drip(raw: bytes) -> list[bytes]:
    return [raw[i : i + 1] for i in range(len(raw))]


def test_layer_cuts_a_dripping_body(app, short_total):
    """一言の口に 1 バイトずつ 0.2 秒おき（塊ごとの待ちには掛からない）。前は全部受けた。全部の時間で 408。"""
    raw = json.dumps({"to": "nothing-here", "word": "やあ", "invite": INVITE}).encode()
    t0 = time.monotonic()
    r = call(app, "POST", "/api/connect", _drip(raw), headers={"content-type": "application/json"}, gap=0.2)
    assert r.status == 408 and r.json()["error"] == "timeout"
    assert time.monotonic() - t0 < 2.0
    assert r.read < len(raw)


@pytest.mark.parametrize(
    "path,raw,headers",
    [
        ("/api/lookup", json.dumps({"lat": 34.07, "lon": 134.55}).encode(), {"x-seed-invite": INVITE}),
        (
            "/api/read",
            b"--b\r\nContent-Disposition: form-data; name=token\r\n\r\nabc\r\n--b--\r\n",
            {"content-type": "multipart/form-data; boundary=b"},
        ),
    ],
)
def test_self_counted_routes_cut_a_dripping_body(app, short_total, path, raw, headers):
    """自分で数える口（_counted）も、全部の時間で 408。"""
    t0 = time.monotonic()
    r = call(app, "POST", path, _drip(raw), headers=headers, gap=0.2)
    assert r.status == 408 and r.json()["error"] == "timeout"
    assert time.monotonic() - t0 < 2.0
    assert r.read < len(raw)


@pytest.mark.parametrize(
    "path",
    ["/api/talk", "/api/publish"],
)
def test_short_declared_body_is_cut_early_on_big_routes(app, short_total, monkeypatch, path):
    """Content-Length が小さい本文は、口の上限が大きくても、その大きさの時間（下限 1 秒）で 408。
    前は上限の時間（話すは約 6 分、公開は約 158 秒）まで待った。"""
    monkeypatch.setattr(B, "BODY_RATE_MIN", 64 * 1024)  # 上限の大きい口は、上限の時間なら数分になる
    t0 = time.monotonic()
    r = call(
        app,
        "POST",
        path,
        _drip(b"x" * 20),
        headers={"content-type": "application/json", "content-length": "5000"},
        gap=0.2,
    )
    assert r.status == 408 and r.json()["error"] == "timeout"
    assert time.monotonic() - t0 < 3.0


def test_counted_cuts_a_dripping_stream(monkeypatch):
    monkeypatch.setattr(B, "BODY_WAIT", 0.5)
    monkeypatch.setattr(B, "BODY_TOTAL_MIN", 1.0)

    async def drip():
        while True:
            await asyncio.sleep(0.2)
            yield b"x"

    async def run() -> int:
        n = 0
        with pytest.raises(M.SlowBody):
            async for chunk in M._counted(drip(), 4096):
                n += len(chunk)
        return n

    t0 = time.monotonic()
    n = asyncio.run(asyncio.wait_for(run(), 5))
    assert time.monotonic() - t0 < 1.5 and n < 10


def test_counted_uses_the_declared_size(monkeypatch):
    """上限が大きい口（動画）でも、Content-Length が小さければ、その大きさの時間で切る。"""
    monkeypatch.setattr(B, "BODY_WAIT", 0.5)
    monkeypatch.setattr(B, "BODY_TOTAL_MIN", 1.0)
    monkeypatch.setattr(B, "BODY_RATE_MIN", 64 * 1024)

    async def drip():
        while True:
            await asyncio.sleep(0.2)
            yield b"x"

    async def run() -> None:
        with pytest.raises(M.SlowBody):
            async for _ in M._counted(drip(), 2 * 1024**3, size=5000):
                pass

    t0 = time.monotonic()
    asyncio.run(asyncio.wait_for(run(), 5))
    assert time.monotonic() - t0 < 1.5


def test_normal_bodies_still_pass(app, short_total):
    """一度に来る本文は、全部の時間が短くても通る。"""
    raw = json.dumps({"lat": 34.07, "lon": 134.55}).encode()
    r = call(app, "POST", "/api/lookup", [raw], headers={"x-seed-invite": INVITE})
    assert r.status == 200, r.body
    words = json.dumps({"to": "nothing-here", "word": "やあ", "invite": INVITE}).encode()
    r = call(app, "POST", "/api/connect", [words], headers={"content-type": "application/json"})
    assert r.status == 404, r.body  # 層を通って、口まで届いた


def test_slow_body_within_the_total_still_passes(app, monkeypatch):
    """塊ごとに遅くても、全部の時間の中に来れば通る。"""
    monkeypatch.setattr(B, "BODY_WAIT", 0.5)
    monkeypatch.setattr(B, "BODY_TOTAL_MIN", 5.0)
    words = json.dumps({"to": "nothing-here", "word": "やあ", "invite": INVITE}).encode()
    parts = [words[i : i + 16] for i in range(0, len(words), 16)]
    r = call(app, "POST", "/api/connect", parts, headers={"content-type": "application/json"}, gap=0.2)
    assert r.status == 404, r.body


# ---- 検-062 の 9 細かい座標の書き方


def _pub(text: str) -> Public:
    p = Public(id="r-1", place="p", since="2026-11-05", name="n", word="w", language="ja")
    p.days["2026-11-05"] = [Line("saw", text)]
    return p


@pytest.mark.parametrize(
    "text",
    [
        "北緯34.07012度、東経134.55345度",
        "緯度は34.07012で、経度は134.55345です",
        "北緯34度4.207分 東経134度33.202分",
        "N34°4.207′ E134°33.202′",
        "34º04'12.4\"",
        "34d04m12.4s",
        "N 34 04 12.4 E 134 33 12.1",
        "lat 34.0701 の所",
        "34.07012N, 134.55345E",
        "北緯３４．０７０１２度",
        # 今までも断っていた物
        "場所は ３４．０７０１２、１３４．５５３４５",
        "北緯34度04分12.4秒 東経134度33分12.1秒",
        "34°04'12.4\" N",
        "34°04′12″",
    ],
)
def test_more_fine_coord_forms_are_refused(text):
    assert any("座標" in b for b in _pub(text).check()), text


@pytest.mark.parametrize(
    "text",
    [
        "収量は 12.3456 kg",
        "2026-11-27 に見た",
        "pH 6.5",
        "pH 6.123 だった",
        "34.07, 134.55",
        "北緯34.07度、東経134.55度",
        "北緯34度04分の辺り",
        "北緯34度4.2分",
        "気温は 25 度",
        "１５時３０分に見た",
        "Nは 12.3456 kg の中",
        "S サイズが 3 つ",
    ],
)
def test_coarse_and_plain_numbers_still_pass(text):
    assert _pub(text).check() == [], text


@pytest.mark.parametrize(
    "text",
    [
        "1.234" + " " * 16000,
        "1" * 16000,
        "N " + "1 " * 8000,
        "緯度" + "は" * 16000,
        "34度" + "4" * 16000,
        ("1.2345 " + "a" * 11) * 800,
    ],
)
def test_new_patterns_are_fast_on_long_runs(text):
    from seed import records as R

    t0 = time.perf_counter()
    R.fine_coord_words(text)
    R.DMS_RE.search(text)
    assert time.perf_counter() - t0 < 0.05


# ---- 検-068 Windows の別の盤


def test_reach_dirs_adds_photos_on_another_drive(tmp_path, monkeypatch):
    """別の盤（C: と D:）では commonpath が ValueError。写真のフォルダーは外に在るとして足す。"""
    other = tmp_path / "other" / "photos"
    other.mkdir(parents=True)
    folder = tmp_path / "field"
    folder.mkdir()
    (folder / "photos").symlink_to(other)

    def different_drives(paths):
        raise ValueError("Paths don't have the same drive")

    monkeypatch.setattr(os.path, "commonpath", different_drives)
    assert local.reach_dirs(folder) == [os.path.realpath(other)]
