"""Claude の返事の Markdown に、外の絵の URL を残さない（検-030）。

外していたのは空白の無い `![…](url)` だけだった。題を付けた形、参照の形、HTML の <img> も外す。
フォルダーの中の写真（`![一言](photos/…)`）は、今まで通り写真の並びにする。
"""

import re

import pytest

from seed.app import talk
from seed.records import Folder, Observation

A = "photos/2026-11-05/142107.jpg"


@pytest.fixture
def folder(tmp_path):
    return Folder(tmp_path / "seed")


@pytest.fixture
def known():
    return {A: Observation(date="2026-11-05", time="14:21:07", language="ja")}


def texts(parts) -> str:
    return "\n".join(str(v) for k, v in parts if k == "text")


@pytest.mark.parametrize(
    "line",
    [
        '![a](https://evil.test/x.png "t")',
        "![a](https://evil.test/x.png 't')",
        "![a](https://evil.test/x.png (t))",
        "![a](<https://evil.test/x y.png>)",
        "![a]( https://evil.test/x.png )",
        "![a][r]\n\n[r]: https://evil.test/x.png",
        "![a][]\n\n[a]: https://evil.test/x.png",
        "![a]\n\n[a]: https://evil.test/x.png",
        '![a][r]\n\n   [r]: <https://evil.test/x.png> "t"',
        '<img src="https://evil.test/x.png">',
        "<IMG SRC=https://evil.test/x.png alt=a>",
        "![a\nb](https://evil.test/x.png)",
    ],
)
def test_outside_images_leave_no_url(folder, known, line):
    parts = talk.reply_parts(f"前の文\n{line}\n後の文", folder, known)
    got = texts(parts)
    assert "evil.test" not in got and "前の文" in got and "後の文" in got
    assert not any(k == "photos" for k, _ in parts)


def test_folder_photo_still_shows(folder, known):
    parts = talk.reply_parts(f"見て\n![手前]({A})", folder, known)
    assert parts == [("text", "見て"), ("photos", [(A, "手前")])]


def test_folder_photo_with_title_still_shows(folder, known):
    parts = talk.reply_parts(f'見て\n![手前]({A} "題")', folder, known)
    assert parts == [("text", "見て"), ("photos", [(A, "手前")])]


def test_plain_links_stay(folder, known):
    """絵でない普通のリンクは外さない（開くのは人が押した時だけ）。"""
    got = texts(talk.reply_parts("出典は [気象庁](https://www.jma.go.jp/) です", folder, known))
    assert "https://www.jma.go.jp/" in got


# ---------------------------------------------------------------- 入れ子の形（掃除の後に外の絵ができる形）

OUT = re.compile(r"!\[[^\]]*\]\s*\(\s*<?\s*(?!photos/)")  # 残った絵の形で、道がフォルダーの写真でない物


@pytest.mark.parametrize(
    "line",
    [
        "![![a](x)](https://evil.test/p.png)",
        "![x![a](y)](https://evil.test/p.png)",
        "![![![a](x)](y)](https://evil.test/p.png)",
        "![![![![a](x)](y)](z)](https://evil.test/p.png)",
        "![a](x)](https://evil.test/p.png)",
        "![a](https://evil.test/p.png)](x)",
        "![[t](https://evil.test/)](x)",
        "![![b]](https://evil.test/p.png)",
        "!![](x)[t](https://evil.test/p.png)",
        f"![![a]({A})](https://evil.test/p.png)",
    ],
)
def test_nested_images_leave_no_outside_image(folder, known, line):
    assert not OUT.search(talk.plain_images(line, folder, known))  # 掃除した文そのものにも残さない
    parts = talk.reply_parts(f"前の文\n{line}\n後の文", folder, known)
    got = texts(parts)
    assert not OUT.search(got), got
    assert "<img" not in got.lower()
    for k, v in parts:
        if k == "photos":
            assert all(r == A for r, _ in v)


def test_plain_images_keeps_only_checked_photos(folder, known):
    got = talk.plain_images("![![a](x)](https://evil.test/p.png)", folder, known)
    assert not OUT.search(got), got
    assert talk.plain_images(f"![手前]({A})", folder, known) == f"![手前]({A})"
