# SPDX-License-Identifier: AGPL-3.0-or-later
"""一言（/api/connect）の回数は、token の欄ではなく門が通した相手で数える（検-009）。"""

import secrets
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_server import TOKEN, public_md

from seed.server import limits as LM
from seed.server.main import create_app
from seed.server.settings import Settings

CODE_A = "inv-aaaa-0001"
CODE_B = "inv-bbbb-0002"


@pytest.fixture
def c(tmp_path: Path) -> TestClient:
    s = Settings(
        api_key="test-key",
        public_dir=tmp_path / "public",
        daily_usd=20.0,
        daily_reads=200,
        per_token_reads=10,
        per_ip_reads=20,
        model="claude-opus-5-5",
        skill_dir=tmp_path / "no-skill",
        invites={CODE_A: "はなこ", CODE_B: "たろう"},
        open=False,
        publish_review=False,
    )
    cl = TestClient(create_app(s))
    for i in range(1, 9):
        r = cl.post(
            "/api/publish", json={"token": TOKEN, "markdown": public_md(id_=f"r-{i}"), "invite": CODE_A}
        )
        assert r.status_code == 200, r.text
    return cl


def send(c: TestClient, code: str, to: str, word: str = "こんにちは", **extra):
    token = secrets.token_hex(16)  # 毎回ちがう token（送り手が選べる欄）
    anon = LM.token_hash(token)[:8]
    body = {"token": token, "to": to, "from": anon, "word": word, "invite": code, **extra}
    return c.post("/api/connect", json=body)


def test_rotating_tokens_same_record_once_a_day(c):
    assert send(c, CODE_A, "r-1").status_code == 200
    r = send(c, CODE_A, "r-1")
    assert r.status_code == 429 and r.json()["kind"] == "pair"
    assert send(c, CODE_A, "r-2").status_code == 200


def test_rotating_tokens_per_who_cap(c):
    codes = [send(c, CODE_A, f"r-{i}").status_code for i in range(1, 8)]
    assert codes == [200] * LM.CONNECT_PER_WHO + [429] * (7 - LM.CONNECT_PER_WHO)
    r = send(c, CODE_A, "r-8")
    assert r.json()["kind"] == "who"


def test_other_invite_name_counted_separately(c):
    for i in range(1, LM.CONNECT_PER_WHO + 1):
        assert send(c, CODE_A, f"r-{i}").status_code == 200
    assert send(c, CODE_A, "r-6").status_code == 429
    assert send(c, CODE_B, "r-1").status_code == 200  # 別の名前は別に数える


def test_rejected_requests_are_not_counted(c):
    for _ in range(LM.CONNECT_PER_WHO + 3):
        assert send(c, CODE_A, "r-1", word="a@b.jp に").status_code == 400  # 検査で落ちる
        assert send(c, CODE_A, "none-1").status_code == 404
    # 数えていないので、通る回は満額残っている
    for i in range(1, LM.CONNECT_PER_WHO + 1):
        assert send(c, CODE_A, f"r-{i}").status_code == 200


def test_open_mode_counts_by_ip(tmp_path):
    s = Settings(
        api_key="test-key",
        public_dir=tmp_path / "public",
        daily_usd=20.0,
        daily_reads=200,
        per_token_reads=10,
        per_ip_reads=20,
        model="claude-opus-5-5",
        skill_dir=tmp_path / "no-skill",
        open=True,
        publish_review=False,
    )
    cl = TestClient(create_app(s))
    for i in range(1, 8):
        cl.post("/api/publish", json={"token": TOKEN, "markdown": public_md(id_=f"r-{i}")})
    codes = [send(cl, "", f"r-{i}").status_code for i in range(1, 8)]
    assert codes == [200] * LM.CONNECT_PER_WHO + [429, 429]
