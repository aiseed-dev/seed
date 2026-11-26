# SPDX-License-Identifier: AGPL-3.0-or-later
"""外の答えを読む長さの上限（検-051）。地理院、農研機構、Open-Meteo、Macrostrat、SoilGrids、Pl@ntNet には
問い合わせず、urlopen と MockTransport を差し替えて。"""

from __future__ import annotations

import io
import json

import httpx
import pytest

from seed import identify
from seed import weather as W
from seed.sources import jp, world


class FakeAnswer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def fake_urlopen(body: bytes):
    return lambda req, timeout=None: FakeAnswer(body)


def test_jp_get_bytes_caps(monkeypatch):
    monkeypatch.setattr(jp, "MAX_ANSWER_BYTES", 1000)
    monkeypatch.setattr(jp.urllib.request, "urlopen", fake_urlopen(b"x" * 1000))
    assert jp.get_bytes("https://example.invalid/a") == b"x" * 1000
    monkeypatch.setattr(jp.urllib.request, "urlopen", fake_urlopen(b"x" * 1001))
    with pytest.raises(ValueError):
        jp.get_bytes("https://example.invalid/a")


def test_world_get_json_caps(monkeypatch):
    monkeypatch.setattr(world, "MAX_ANSWER_BYTES", 1000)
    small = json.dumps({"elevation": [3.0]}).encode()
    monkeypatch.setattr(world.urllib.request, "urlopen", fake_urlopen(small))
    assert world.get_json("https://example.invalid/a") == {"elevation": [3.0]}
    monkeypatch.setattr(world.urllib.request, "urlopen", fake_urlopen(b" " * 2000 + small))
    with pytest.raises(ValueError):
        world.get_json("https://example.invalid/a")


def big_transport(n: int):
    return httpx.MockTransport(
        lambda r: httpx.Response(200, content=b" " * n + b"{}", headers={"content-type": "application/json"})
    )


def test_plantnet_answer_caps(monkeypatch):
    monkeypatch.setattr(identify, "MAX_ANSWER_BYTES", 1000)
    with pytest.raises(identify.IdentifyError) as e:
        identify.identify([b"\xff\xd8x"], key="k", transport=big_transport(5000))
    assert e.value.word == "identify_failed"
    assert identify.identify([b"\xff\xd8x"], key="k", transport=big_transport(100)).candidates == []


def test_weather_answer_caps(monkeypatch):
    monkeypatch.setattr(W, "MAX_ANSWER_BYTES", 1000)
    with pytest.raises(W.WeatherError) as e:
        W._request("https://example.invalid/w", {}, transport=big_transport(5000))
    assert e.value.word == "weather_bad_answer"
    assert W._request("https://example.invalid/w", {}, transport=big_transport(100)) == {}
