# SPDX-License-Identifier: AGPL-3.0-or-later
"""小さい物（検-032）: 画素のとても多い画像は「出せない」、id の無い tool_use は飛ばす。"""

from __future__ import annotations

import json

import pytest
from PIL import Image
from test_app import FakePage
from test_photos import make_jpeg

from seed import direct, photos
from seed.app import photo as app_photo
from seed.app.main import App


@pytest.fixture
def big(tmp_path, monkeypatch):
    """Pillow の画素の上限を小さくして、その二倍を超える画像を作る（本物の大きな画像は作らない）。"""
    path = make_jpeg(tmp_path / "big.jpg", size=(200, 200))
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 10_000)
    return path


def test_decompression_bomb_is_a_photo_error(big):
    for fn in (photos.shrink, photos.exif_info):
        with pytest.raises(photos.PhotoError) as e:
            fn(big)
        assert e.value.word == "not_image"


def test_app_cannot_show_a_bomb_but_does_not_fall(big):
    app_photo._shrunk.cache_clear()
    assert app_photo.load(big, app_photo.SMALL) is None


# ---------------------------------------------------------------- id の無い tool_use


class FakeTransport:
    via = "fake"
    model = "claude-opus-5-5"

    def __init__(self, replies):
        self.replies = list(replies)
        self.sent: list[list[dict]] = []

    def send(self, messages):
        self.sent.append(json.loads(json.dumps(messages)))
        content, stop = self.replies.pop(0)
        return direct.Reply(content, stop, {"input_tokens": 1, "output_tokens": 1}, self.model)


@pytest.fixture
def desk(seedfolder):
    a = App(FakePage(), str(seedfolder))
    return direct.Desk(a.folder, a.settings)


def test_tool_use_without_id_is_skipped(desk):
    t = FakeTransport(
        [
            (
                [
                    {"type": "text", "text": "見ます"},
                    {"type": "tool_use", "name": "list_observations", "input": {}},
                ],
                "tool_use",
            ),
        ]
    )
    messages: list[dict] = []
    out = direct.run(t, desk, messages, "観察は？")
    assert out.text == "見ます"
    assert all(
        b.get("type") != "tool_use" for m in messages if isinstance(m["content"], list) for b in m["content"]
    )


def test_tool_use_without_id_next_to_a_good_one(desk):
    t = FakeTransport(
        [
            (
                [
                    {"type": "tool_use", "id": None, "name": "list_observations", "input": {}},
                    {"type": "tool_use", "id": "ok", "name": "list_observations", "input": {}},
                ],
                "tool_use",
            ),
            ([{"type": "text", "text": "済み"}], "end_turn"),
        ]
    )
    messages: list[dict] = []
    out = direct.run(t, desk, messages, "観察は？")
    assert out.text == "済み"
    assert [r["tool_use_id"] for r in messages[2]["content"]] == ["ok"]


def test_close_open_uses_skips_a_use_without_id():
    messages = [{"role": "assistant", "content": [{"type": "tool_use", "name": "x", "input": {}}]}]
    direct._close_open_uses(messages, "why")  # 落ちない
