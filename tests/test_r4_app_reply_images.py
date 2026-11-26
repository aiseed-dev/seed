"""返事の絵の掃除: 安全な写真を抜いた後の残りの字に、外の絵の書き方を残さない（検-057。検-030 の直しの抜け）。

`reply_parts` は、フォルダーの写真の書き方を行から抜いて写真の並びにする。抜いた後に `!` と `[一言](外)` が
隣り合うと、新しい絵の書き方が出来ていた。参照の定義の行で、URL が次の行に続く形も残っていた。
"""

import re

import pytest

from seed.app import talk
from seed.records import Folder, Observation

A = "photos/2026-11-01/IMG_0001.jpg"
EVIL = "198.51.100.7"

# 残った絵の書き方（行の中の形と参照の形）。道を問わず、文の塊（Markdown 一つ）ごとに一つも残さない
ANY_IMG = re.compile(r"!\[[^\]]*\]")
REF_DEF = re.compile(r"^ {0,3}\[[^\]]+\]:", re.MULTILINE)


@pytest.fixture
def folder(tmp_path):
    return Folder(tmp_path / "seed")


@pytest.fixture
def known():
    return {A: Observation(date="2026-11-01", time="10:00:00", language="ja")}


def texts(parts) -> str:
    return "\n".join(str(v) for k, v in parts if k == "text")


def photos_of(parts) -> list[str]:
    return [r for k, v in parts if k == "photos" for r, _ in v]


@pytest.mark.parametrize(
    "line",
    [
        # 指摘の形
        f"!![a]({A})[b](http://{EVIL}/p.png?d=himitsu)",
        f"説明 !![a]({A})[けしき](http://{EVIL}/p.png) 続き",
        f"[r]:\nhttp://{EVIL}/r.png\n\n!![a]({A})[b][r]",
        f"!!![a]({A})[b](http://{EVIL}/p.png)",
        f"!!!![a]({A})![a]({A})[b](http://{EVIL}/p.png)",
        # 自分で考えた形
        f"![a]({A})!![a]({A})[b](http://{EVIL}/p.png)",  # 安全な写真が二つ並ぶ
        f"!![a]({A})[b][]\n\n[b]: http://{EVIL}/p.png",  # 抜いた後に `![b][]`
        f"!![a]({A})[b]\n\n[b]: http://{EVIL}/p.png",  # 抜いた後に `![b]`（短い参照）
        f"!![a]({A})[b]( http://{EVIL}/p.png )",  # 空白入りの inline
        f'!![a]({A})[b](http://{EVIL}/p.png "t")',  # 題付きの inline
        f"!![a]({A})[b](<http://{EVIL}/p q.png>)",  # <道>
        f"!![a]({A})[b\nc](http://{EVIL}/p.png)",  # 一言が行を跨ぐ
        f"![x![a]({A})](http://{EVIL}/p.png)",  # 入れ子の中の安全な写真
        f"<im![a]({A})g src=http://{EVIL}/p.png>",  # 抜いた後に <img>
        f"!![a]({A})[b](http://{EVIL}/p.png) と !![a]({A})[c](http://{EVIL}/q.png)",  # 一行に二つ
    ],
)
def test_no_image_syntax_after_safe_photo_is_cut(folder, known, line):
    parts = talk.reply_parts(f"前の文\n{line}\n後の文", folder, known)
    got = texts(parts)
    for k, block in parts:  # 外の URL は、押した時だけ開く普通のリンクとしてなら残ってよい
        if k == "text":
            assert not ANY_IMG.search(str(block)), block
            assert not REF_DEF.search(str(block)), block
    assert "<img" not in got.lower(), got
    assert "前の文" in got and "後の文" in got
    assert set(photos_of(parts)) <= {A}


@pytest.mark.parametrize(
    "text",
    [
        f"[r]:\nhttp://{EVIL}/r.png",
        f"  [r]:   \n   http://{EVIL}/r.png",
        f'[r]:\n<http://{EVIL}/r.png> "t"',
        f"[r]:\thttp://{EVIL}/r.png",
    ],
)
def test_reference_definition_on_next_line_removed(folder, known, text):
    got = talk.plain_images(f"前\n{text}\n後", folder, known)
    assert EVIL not in got, got
    assert not REF_DEF.search(got), got
    assert "前" in got and "後" in got


def test_reference_definition_with_url_next_line_no_ref_left(folder, known):
    parts = talk.reply_parts(f"[r]:\nhttp://{EVIL}/r.png\n\n!![a]({A})[b][r]", folder, known)
    got = texts(parts)
    assert EVIL not in got and not REF_DEF.search(got), got
    assert photos_of(parts) == [A]


def test_safe_photo_still_shown_with_text_around(folder, known):
    """直しの後も、フォルダーの写真は写真の並びになり、前後の字は文の塊に残る。"""
    parts = talk.reply_parts(f"見て ![手前]({A}) です", folder, known)
    assert parts == [("text", "見て  です"), ("photos", [(A, "手前")])]


def test_plain_link_after_safe_photo_stays_link(folder, known):
    """絵でない普通のリンク（押した時だけ開く）は、検-030 の時と同じく残す。"""
    parts = talk.reply_parts(f"![a]({A}) 出典は [気象庁](https://www.jma.go.jp/) です", folder, known)
    assert "[気象庁](https://www.jma.go.jp/)" in texts(parts)
