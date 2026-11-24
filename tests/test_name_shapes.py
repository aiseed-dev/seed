# SPDX-License-Identifier: AGPL-3.0-or-later
"""名前の形（id・写真の名・つなぎの名）は、終わりの改行を通さない。"""

import pytest
from test_server import TOKEN, client_for, public_md

from seed import records as R
from seed.server.publish import CONNECTION_NAME_RE
from seed.server.settings import Settings


@pytest.fixture
def settings(tmp_path):
    return Settings(
        api_key="k",
        public_dir=tmp_path / "public",
        daily_usd=20.0,
        daily_reads=200,
        per_token_reads=10,
        per_ip_reads=20,
        model="claude-opus-5-5",
        skill_dir=tmp_path / "no-skill",
        invites={},
        open=True,
        publish_review=False,
    )


def test_id_re_rejects_trailing_newline():
    assert R.ID_RE.match("kensa-x")
    assert not R.ID_RE.match("kensa-x\n")


def test_safe_photo_name_rejects_trailing_newline():
    assert R.safe_photo_name("a.jpg")
    assert not R.safe_photo_name("a.jpg\n")
    assert not R.safe_photo_name("2026-11-05_a.jpg\n")


def test_connection_name_re_rejects_trailing_newline():
    assert CONNECTION_NAME_RE.match("a-1")
    assert not CONNECTION_NAME_RE.match("a-1\n")


@pytest.mark.parametrize("rid", ["kensa-x\n", "kensa-x\n\n"])
def test_publish_rejects_id_with_trailing_newline(settings, rid):
    c = client_for(settings)
    r = c.post("/api/publish", json={"token": TOKEN, "markdown": public_md(id_=rid)})
    assert r.status_code == 400, r.text
    assert not [p for p in settings.public_dir.glob("*") if p.name.startswith("kensa")]


def test_other_shapes_reject_trailing_newline():
    for rx, ok in [
        (R.DATE_RE, "2026-11-05"),
        (R.TIME_RE, "12:00:00"),
        (R.KEY_RE, "overall"),
        (R.CHECK_KEY_RE, "h3"),
    ]:
        assert rx.match(ok) and not rx.match(ok + "\n")
