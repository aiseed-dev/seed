# SPDX-License-Identifier: AGPL-3.0-or-later
"""POST /api/lookup（招待コードはヘッダー、座標は JSON。検-011）。"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_server import fake_sources

from seed import lookup as L
from seed.server.main import create_app
from seed.server.settings import Settings

CODE = "inv-lookup-0001"
H = {"x-seed-invite": CODE}


@pytest.fixture
def c(tmp_path: Path, monkeypatch) -> TestClient:
    monkeypatch.setattr(L, "_load", fake_sources)
    L.clear_cache()
    s = Settings(
        api_key="test-key",
        public_dir=tmp_path / "public",
        daily_usd=20.0,
        daily_reads=200,
        per_token_reads=10,
        per_ip_reads=20,
        model="claude-opus-5-5",
        skill_dir=tmp_path / "no-skill",
        invites={CODE: "てすと"},
        open=False,
    )
    return TestClient(create_app(s))


BODY = {"lat": 34.05, "lon": 134.25}


def test_post_works_like_get(c):
    r = c.post("/api/lookup", headers=H, json={**BODY, "language": "ja_JP"})
    assert r.status_code == 200
    g = c.get("/api/lookup", headers=H, params={**BODY, "language": "ja_JP"})
    assert r.json() == g.json() and r.json()["data"][0]["key"] == "elevation"


def test_post_without_code_is_403(c):
    assert c.post("/api/lookup", json=BODY).status_code == 403
    assert c.post("/api/lookup", headers={"x-seed-invite": "nope"}, json=BODY).status_code == 403


def test_get_header_and_query(c):
    assert c.get("/api/lookup", headers=H, params=BODY).status_code == 200
    assert c.get("/api/lookup", params={**BODY, "invite": CODE}).status_code == 200
    assert c.get("/api/lookup", params=BODY).status_code == 403


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"[]",
        b"{}",
        b'{"lat": "x", "lon": 1}',
        b'{"lat": true, "lon": 1}',
        b'{"lat": 1}',
        b'{"lat": NaN, "lon": 1}',
        b'{"lat": 100, "lon": 0}',
    ],
)
def test_post_bad_body_is_400(c, raw):
    r = c.post("/api/lookup", headers={**H, "content-type": "application/json"}, content=raw)
    assert r.status_code == 400 and r.json()["error"] == "bad_center"


def test_post_oversized_body_is_413(c):
    big = b'{"lat": 1, "lon": 1, "language": "' + b"a" * 5000 + b'"}'
    r = c.post("/api/lookup", headers={**H, "content-type": "application/json"}, content=big)
    assert r.status_code == 413
