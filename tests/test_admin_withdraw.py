# SPDX-License-Identifier: AGPL-3.0-or-later
"""動かす人の取り下げ: 公開が無くても、持ち主の記録か預かりの跡が残っていれば外せる（検-015）。LOT_ID_RE の行末も。"""

from dataclasses import replace
from pathlib import Path

import pytest

from seed import lots
from seed.server import publish as P
from seed.server.settings import Settings

TOKEN = "t" * 32


@pytest.fixture
def s(tmp_path: Path) -> Settings:
    return Settings(
        api_key="test-key",
        public_dir=tmp_path / "public",
        daily_usd=20.0,
        daily_reads=200,
        per_token_reads=10,
        per_ip_reads=20,
        model="claude-opus-5-5",
        skill_dir=tmp_path / "no-skill",
        open=True,
        publish_review=True,
    )


def test_returned_id_can_be_released_by_admin(s):
    from test_server import public_md

    P.publish(s, TOKEN, public_md(id_="a-1"), {})
    assert P.load_owners(s.owners_path).get("a-1")
    P.return_pending(s, "a-1", "写真が足りない")
    assert not P.pending_path(s, "a-1").exists()
    assert "a-1" in P.load_owners(s.owners_path)  # 持ち主だけが残っている
    assert "a-1" in P.load_owners(P.returned_path(s))
    P.withdraw_as_admin(s, "a-1")
    assert "a-1" not in P.load_owners(s.owners_path)
    assert "a-1" not in P.load_owners(P.returned_path(s))
    with pytest.raises(P.PublishError) as e:
        P.withdraw_as_admin(s, "a-1")
    assert e.value.status == 404


def test_admin_withdraw_of_unknown_id_is_404(s):
    with pytest.raises(P.PublishError) as e:
        P.withdraw_as_admin(s, "none-1")
    assert e.value.status == 404


def test_admin_withdraw_public_still_works(s):
    from test_server import public_md

    s2 = replace(s, publish_review=False)
    P.publish(s2, TOKEN, public_md(id_="a-1"), {})
    assert P.public_path(s2, "a-1").exists()
    P.withdraw_as_admin(s2, "a-1")
    assert not P.public_path(s2, "a-1").exists() and "a-1" not in P.load_owners(s2.owners_path)


def test_lot_id_rejects_trailing_newline():
    assert lots.LOT_ID_RE.match("lot-1") and not lots.LOT_ID_RE.match("lot-1\n")
