# SPDX-License-Identifier: AGPL-3.0-or-later
"""草の名（/api/identify）の数えと、写真の書き直しと、鍵をログに書かない事（検-128、検-129、検-130）。

Pl@ntNet は呼ばない（identify.identify を差し替えるか、httpx.MockTransport）。
"""

from __future__ import annotations

import io
import logging
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from seed import identify as I
from seed.server import gate
from seed.server.limits import PLANTNET_RESERVE, LimitReached, Limits
from seed.server.main import create_app
from seed.server.settings import Settings

TOKEN = "t" * 32
A = "inv-code-aaaa-1234"
B = "inv-code-bbbb-1234"
INV = "inv-list-line-1234"  # 招待コードの一覧の行（草の名は断る）
GPS = 0x8825


def jpeg(gps: bool = False, orientation: int | None = None, size=(32, 16)) -> bytes:
    img = Image.new("RGB", size, (40, 120, 40))
    exif = img.getexif()
    if gps:
        exif[GPS] = {1: "N", 2: (34.0, 4.0, 12.3456), 3: "E", 4: (134.0, 33.0, 21.9876)}
    if orientation is not None:
        exif[0x0112] = orientation
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif)
    return buf.getvalue()


def make(tmp_path: Path, **kw) -> Settings:
    base = {
        "api_key": None,
        "public_dir": tmp_path / "public",
        "daily_usd": 20.0,
        "daily_reads": 200,
        "per_token_reads": 10,
        "per_ip_reads": 20,
        "model": "claude-opus-5-5",
        "skill_dir": tmp_path / "no-skill",
        "invites": {INV: "list"},
        "tokens_path": tmp_path / "etc" / "tokens.json",
        "open": False,
        "plantnet_key": "fake-plantnet-key",
    }
    base.update(kw)
    return Settings(**base)


def client(tmp_path: Path, **kw) -> TestClient:
    """A と B は token の呼び名。post に A か B を渡すと、その token で呼ぶ（草の名の口は token の人だけ）。"""
    st = make(tmp_path, **kw)
    c = TestClient(create_app(st))
    c.codes = {
        A: gate.add(st.tokens_path, "あ", ["member"], 30),
        B: gate.add(st.tokens_path, "い", ["member"], 30),
    }
    return c


@pytest.fixture
def sent(monkeypatch):
    """偽の Pl@ntNet。送られた写真を残す。返す残りは sent.remaining で変えられる。"""

    class Fake:
        def __init__(self) -> None:
            self.photos: list[list[bytes]] = []
            self.remaining: int | None = 499

        def __call__(self, images, key=None, language="ja", **kw):
            self.photos.append(list(images))
            return I.Identification([], self.remaining, {})

    fake = Fake()
    monkeypatch.setattr(I, "identify", fake)
    return fake


def post(c: TestClient, invite: str, photo: bytes | None = None):
    return c.post(
        "/api/identify",
        data={"token": TOKEN, "invite": getattr(c, "codes", {}).get(invite, invite)},
        files=[("photos", ("1.jpg", photo or jpeg(), "image/jpeg"))],
    )


def test_whole_cap_stops_at_setting(tmp_path, sent):
    c = client(tmp_path, daily_identify=3, per_person_identify=10)
    codes = [post(c, A if i % 2 else B).status_code for i in range(3)]
    assert codes == [200, 200, 200]
    r = post(c, A)
    assert r.status_code == 429 and r.json()["kind"] == "daily"
    assert len(sent.photos) == 3


def test_zero_closes_identify(tmp_path, sent):
    c = client(tmp_path, daily_identify=0)
    r = post(c, A)
    assert r.status_code == 429 and r.json()["kind"] == "closed" and not sent.photos


def test_per_person_cap_stops_one_caller_only(tmp_path, sent):
    c = client(tmp_path, per_person_identify=2)
    assert [post(c, A).status_code for _ in range(2)] == [200, 200]
    r = post(c, A)
    assert r.status_code == 429 and r.json()["kind"] == "who"
    assert post(c, B).status_code == 200  # 同じ番地でも、ほかの人は通る


def test_one_ipv6_64_is_one_network():
    lim = Limits(200, 10, 20, 20.0, daily_identify=10_000, per_person_identify=10_000)
    ok = 0
    for i in range(1, 601):
        try:
            lim.take_identify("あ", f"2001:db8:1:2::{i:x}")
            ok += 1
        except LimitReached as e:
            assert e.kind == "ip"
    assert ok == 20 * 3 and list(lim.identifies_by_ip) == ["2001:db8:1:2::/64"]
    lim.take_identify("あ", "2001:db8:1:3::1")  # 隣の /64 は別
    # 照会も /64 で一つ
    ok = 0
    for i in range(1, 601):
        try:
            lim.take_lookup(f"2001:db8:1:2::{i:x}")
            ok += 1
        except LimitReached:
            pass
    assert ok == 20 * 3


def test_identify_does_not_use_lookup_allowance(tmp_path, sent):
    c = client(tmp_path, per_person_identify=100, per_ip_reads=2)
    app = c.app
    codes = [post(c, A).status_code for _ in range(7)]
    assert codes.count(200) == 6 and codes[-1] == 429  # 番地ごと 2 × 3
    lim = app.state.limits
    for _ in range(6):
        lim.take_lookup("testclient")  # 照会の数えは手つかず
    with pytest.raises(LimitReached):
        lim.take_lookup("testclient")


def test_low_plantnet_remaining_closes_early(tmp_path, sent):
    c = client(tmp_path)
    sent.remaining = PLANTNET_RESERVE + 1
    assert post(c, A).status_code == 200
    sent.remaining = PLANTNET_RESERVE
    assert post(c, A).status_code == 200  # 残りを知るのは答えの後
    r = post(c, B)
    assert r.status_code == 429 and r.json()["kind"] == "reserve"
    assert len(sent.photos) == 2


def test_counters_reset_on_new_day():
    lim = Limits(200, 10, 20, 20.0, daily_identify=1, per_person_identify=1)
    lim.take_identify("あ", "198.51.100.1")
    lim.note_plantnet(3)
    with pytest.raises(LimitReached):
        lim.take_identify("い", "198.51.100.2")
    lim.day = "2000-01-01"
    lim.take_identify("あ", "198.51.100.1")
    assert lim.identifies == 1 and lim.plantnet_remaining is None


def test_gps_exif_does_not_reach_plantnet(tmp_path, sent):
    c = client(tmp_path)
    raw = jpeg(gps=True, orientation=6)  # 横 32、縦 16 を 90 度回して見せる印
    assert Image.open(io.BytesIO(raw)).getexif().get_ifd(GPS)
    assert post(c, A, raw).status_code == 200
    got = sent.photos[0][0]
    img = Image.open(io.BytesIO(got))
    assert img.format == "JPEG" and not img.getexif() and not img.getexif().get_ifd(GPS)
    assert img.size == (16, 32)  # 向きは画素に焼いた


def test_unopenable_jpeg_is_415(tmp_path, sent):
    c = client(tmp_path)
    r = post(c, A, b"\xff\xd8\xff\xe0" + b"\0" * 100)
    assert r.status_code == 415 and r.json()["error"] == "jpeg_only" and not sent.photos


def test_invite_list_line_is_refused_but_not_counted_as_a_miss(tmp_path, sent):
    c = client(tmp_path)
    for _ in range(12):  # 間違えた回数なら 10 回で止まる。正しいコードなので止まらない
        r = post(c, INV)
        assert r.status_code == 403 and r.json()["error"] == "invite_required"
        assert r.json()["reason"] == "invite_list" and "パスキー" in r.json()["detail"][0]
    assert not sent.photos
    assert post(c, A).status_code == 200  # 同じ番地で token は通る


def test_token_open_and_home_pass(tmp_path, sent):
    for name in ("a", "b", "c"):
        (tmp_path / name).mkdir()
    assert post(client(tmp_path / "a"), A).status_code == 200
    assert post(client(tmp_path / "b", open=True), "").status_code == 200
    assert (
        post(client(tmp_path / "c", home=tmp_path / "c"), INV).status_code == 200
    )  # 家のサーバーは招待コードのまま


def test_key_not_in_logs_at_info(caplog):
    seen = []

    def answer(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        return httpx.Response(200, json={"results": []})

    caplog.set_level(logging.INFO)  # root を INFO に
    I.identify([jpeg()], key="SECRET-KEY-123", transport=httpx.MockTransport(answer))
    assert seen and "SECRET-KEY-123" in seen[0]  # 鍵は URL に載る
    assert "SECRET-KEY-123" not in caplog.text
