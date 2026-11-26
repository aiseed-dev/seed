# SPDX-License-Identifier: AGPL-3.0-or-later
"""検-060（読めない md で取り下げが静的サイトに残る）と、検-062 の 1、2、5、6、7、9。"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_server import TOKEN, public_md

from seed import index
from seed import lookup as L
from seed import records as R
from seed.records import Line, Public
from seed.server import connect as C
from seed.server import gate, pages
from seed.server import home as H
from seed.server import limits as LM
from seed.server import publish as P
from seed.server.main import create_app
from seed.server.settings import Settings

INVITE = "inv-test-code-1234"


@pytest.fixture(autouse=True)
def no_lookup(monkeypatch):
    monkeypatch.setattr(L, "_load", lambda: None)
    L.clear_cache()
    yield
    L.clear_cache()


def settings(tmp_path: Path, **kw) -> Settings:
    kw.setdefault("publish_review", False)
    return Settings(
        api_key=None,
        public_dir=tmp_path / "public",
        daily_usd=20.0,
        daily_reads=200,
        per_token_reads=10,
        per_ip_reads=20,
        model="claude-opus-5-5",
        skill_dir=tmp_path / "no-skill",
        invites={INVITE: "てすと"},
        open=False,
        **kw,
    )


def publish(c: TestClient, rid: str, markdown: str | None = None):
    return c.post(
        "/api/publish", json={"token": TOKEN, "markdown": markdown or public_md(id_=rid), "invite": INVITE}
    )


# ---- 検-060


def test_withdraw_removes_the_site_page_even_with_an_unreadable_md(tmp_path, caplog):
    s = settings(tmp_path)
    c = TestClient(create_app(s))
    assert publish(c, "mmm-himitsu").status_code == 200
    assert publish(c, "zzz-ato").status_code == 200
    site = s.site_dir
    assert (site / "p" / "mmm-himitsu.html").is_file()
    (s.public_dir / "aaa-kowareta.md").symlink_to(tmp_path / "nothing-there")  # 指す先の無い繋ぎ
    (s.public_dir / "bbb-dir.md").mkdir()  # フォルダーが *.md の名
    with caplog.at_level(logging.WARNING, logger="seed.server"):
        r = c.request("DELETE", "/api/publish/mmm-himitsu", json={"token": TOKEN, "invite": INVITE})
    assert r.status_code == 200 and r.json()["withdrawn"] is True
    assert not (site / "p" / "mmm-himitsu.html").exists()
    assert not (site / "public" / "mmm-himitsu.md").exists()
    assert (site / "p" / "zzz-ato.html").is_file()  # 読めない物より名の順が後ろの記録も書く
    lines = [m for m in caplog.messages if "aaa-kowareta.md" in m]
    assert len(lines) == 1 and "nothing-there" not in lines[0]


def test_rebuild_logs_when_the_site_cannot_be_written(tmp_path, caplog, monkeypatch):
    s = settings(tmp_path)
    s.public_dir.mkdir(parents=True)

    def broken(_settings):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(pages, "write_site", broken)
    with caplog.at_level(logging.WARNING, logger="seed.server"):
        P.rebuild(s)
    assert any("静的サイト" in m for m in caplog.messages)


# ---- 検-062 の 1


def test_net_of_drops_the_scope_of_ipv6():
    assert LM.net_of("fe80::1%eth0") == "fe80::/64"
    assert LM.net_of("fe80::2%wlan0") == LM.net_of("fe80::1") == "fe80::/64"
    assert LM.net_of("2001:db8:1:2::5%3") == "2001:db8:1:2::/64"
    assert LM.net_of("192.0.2.1") == "192.0.2.1" and LM.net_of("unknown") == "unknown"


# ---- 検-062 の 2


def test_connect_rebuilds_once(tmp_path, monkeypatch):
    c = TestClient(create_app(settings(tmp_path)))
    assert publish(c, "r-1").status_code == 200
    n = [0]
    real = P.rebuild

    def counted(st):
        n[0] += 1
        return real(st)

    monkeypatch.setattr(P, "rebuild", counted)
    monkeypatch.setattr(C, "rebuild", counted)
    r = c.post("/api/connect", json={"to": "r-1", "word": "こんにちは", "invite": INVITE})
    assert r.status_code == 200, r.text
    assert n[0] == 1  # 錠の中の一度だけ（前は錠の外でもう一度）


def test_index_temporary_name_differs_each_time(tmp_path):
    pub = tmp_path / "public"
    pub.mkdir()
    (pub / "r-1.md").write_text(public_md(id_="r-1"), encoding="utf-8")
    (pub / "index.json.tmp").mkdir()  # 前の決まった一時の名を塞ぐ
    out = index.write_index(pub, tmp_path / "connections")
    assert out["total"]["records"] == 1 and (pub / "index.json").is_file()


def test_index_written_side_by_side_does_not_fail(tmp_path):
    pub = tmp_path / "public"
    pub.mkdir()
    for i in range(30):
        (pub / f"r-{i}.md").write_text(public_md(id_=f"r-{i}"), encoding="utf-8")
    errors: list[BaseException] = []

    def write():
        try:
            for _ in range(15):
                index.write_index(pub, tmp_path / "connections")
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=write) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors and not any(t.is_alive() for t in threads)
    assert not [p for p in pub.iterdir() if p.name.startswith(".") or p.suffix == ".tmp"]


# ---- 検-062 の 5


def test_id_has_a_length_limit():
    assert R.ID_RE.match("a" * R.ID_MAX) and not R.ID_RE.match("a" * (R.ID_MAX + 1))
    assert R.ID_MAX >= len("2026-11-05-yoshino-ai-1")  # 今の tests と記録の形の id
    p = Public(id="a" * (R.ID_MAX + 1), place="p", since="2026-11-05", name="n", word="w")
    assert any("id" in b for b in p.check())


def test_long_names_are_404_not_500(tmp_path):
    s = settings(tmp_path)
    c = TestClient(create_app(s), raise_server_exceptions=False)
    long = "a" * 300
    assert c.get(f"/p/{long}").status_code == 404
    assert c.get(f"/public/{long}.md").status_code == 404
    r = c.get(f"/api/publish/{long}/state", headers={"x-seed-invite": INVITE, "x-seed-token": TOKEN})
    assert r.status_code == 404
    r = c.post("/api/connect", json={"to": long, "word": "やあ", "invite": INVITE})
    assert r.status_code in (400, 404)


# ---- 検-062 の 6


def test_video_where_drops_nan_and_infinity():
    got = H.where_of('{"lat": NaN, "lon": Infinity, "accuracy": -Infinity, "heading": 1e400}')
    assert got == {}
    assert H.where_of('{"lat": 34.07, "lon": 134.55, "accuracy": 10}') == {
        "lat": 34.07,
        "lon": 134.55,
        "accuracy": 10,
    }
    assert H.where_of('{"lat": ' + "9" * 400 + "}") == {}  # float にできない大きさの整数


# ---- 検-062 の 7


def _key(tmp_path, monkeypatch, data: bytes, mode: int) -> Path:
    k = tmp_path / "log-key"
    k.write_bytes(data)
    os.chmod(k, mode)
    monkeypatch.setenv("KAGI_LOG_KEY_FILE", str(k))
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    return k


def test_short_or_loose_log_key_is_warned(tmp_path, monkeypatch, caplog):
    _key(tmp_path, monkeypatch, b"x", 0o644)
    with caplog.at_level(logging.WARNING):
        j = gate.Journal(tmp_path / "audit.log")
    assert j.state == "on"  # 断りはしない
    text = "\n".join(caplog.messages)
    assert "644" in text and "バイト" in text


@pytest.mark.parametrize("mode", [0o600, 0o400])
def test_good_log_key_is_quiet(tmp_path, monkeypatch, caplog, mode):
    """systemd の LoadCredential は 0400 で渡す。ほかの人に許しが無ければ静か。"""
    _key(tmp_path, monkeypatch, os.urandom(32), mode)
    with caplog.at_level(logging.WARNING):
        j = gate.Journal(tmp_path / "audit.log")
    assert j.state == "on" and not caplog.messages


@pytest.mark.parametrize("mode", [0o640, 0o644])
def test_log_key_readable_by_others_is_warned(tmp_path, monkeypatch, caplog, mode):
    _key(tmp_path, monkeypatch, os.urandom(32), mode)
    with caplog.at_level(logging.WARNING):
        j = gate.Journal(tmp_path / "audit.log")
    assert j.state == "on"
    assert len(caplog.messages) == 1 and f"{mode:03o}" in caplog.messages[0]


# ---- 検-062 の 9


def _pub(text: str) -> Public:
    p = Public(id="r-1", place="p", since="2026-11-05", name="n", word="w", language="ja")
    p.days["2026-11-05"] = [Line("saw", text)]
    return p


@pytest.mark.parametrize(
    "text",
    [
        "場所は ３４．０７０１２、１３４．５５３４５",
        "北緯34度04分12.4秒 東経134度33分12.1秒",
        "北緯３４度０４分１２．４秒",
        "34°04'12.4\" N",
        "34°04′12″",
    ],
)
def test_fine_coords_in_other_forms_are_refused(text):
    assert any("座標" in b for b in _pub(text).check())


@pytest.mark.parametrize(
    "text", ["気温は 25 度", "北緯34度04分の辺り", "１５時３０分に見た", "34.07, 134.55"]
)
def test_coarse_words_still_pass(text):
    assert _pub(text).check() == []


def test_publish_refuses_full_width_and_dms_coords(tmp_path):
    c = TestClient(create_app(settings(tmp_path)))
    for extra in ("３４．０７０１２、１３４．５５３４５", "北緯34度04分12.4秒 東経134度33分12.1秒"):
        p = Public.parse(public_md(id_="r-9"))
        p.days["2026-11-05"].append(Line("saw", extra))
        r = publish(c, "r-9", p.render())
        assert r.status_code == 400, r.text


@pytest.mark.parametrize("text", ["電話は ０９０－１２３４－５６７８ まで", "〒７７６－０００１"])
def test_full_width_phone_numbers_are_refused(text):
    assert any("電話" in b for b in _pub(text).check())


# ---- set_expect（本人が ## Expect に書いた行を残す）


def test_set_expect_keeps_the_farmers_lines(tmp_path):
    from seed.records import Hypotheses

    h = Hypotheses(language="ja")
    h.add("微高地にある")
    h.add("低い氾濫原")
    h.expect = [Line("h1", "holds: a; fails: b; visible: no"), Line("note", "本人のメモの行")]
    h.set_expect(
        [Line("h1", "holds: x; fails: y; visible: yes", 0.5), Line("h2", "holds: c"), Line("x", "no")], "m"
    )
    assert [(l.key, l.text) for l in h.expect] == [
        ("h1", "holds: x; fails: y; visible: yes"),
        ("h2", "holds: c"),
        ("note", "本人のメモの行"),
    ]
    path = tmp_path / "hypotheses.md"
    h.write(path)
    assert [l.key for l in Hypotheses.read(path).expect] == ["h1", "h2", "note"]
    h.set_expect([Line("h2", "holds: d")], "m2")  # 本人の行は二度目も残り、重ならない
    assert [l.key for l in h.expect] == ["h2", "note"] and h.model == "m2"
