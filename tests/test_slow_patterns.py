# SPDX-License-Identifier: AGPL-3.0-or-later
"""細かい座標と個人の情報の形が、長い並びで二乗に遅くならない事（検-039）。"""

from __future__ import annotations

import time

import pytest

from seed import records as R
from seed.records import Line, Public

SPACES = "1.234" + " " * 16000
LETTERS = "a" * 16000


def _fast(fn, *args) -> float:
    t0 = time.perf_counter()
    fn(*args)
    return time.perf_counter() - t0


@pytest.mark.parametrize("text", [SPACES, LETTERS, "1" * 16000, "a@" + "b" * 16000])
def test_patterns_are_fast_on_long_runs(text):
    assert _fast(R.FINE_COORD_RE.search, text) < 0.05
    assert _fast(R.PERSONAL_RE.search, text) < 0.05
    assert _fast(R.fine_coords, text) < 0.05
    assert _fast(R.clean_context, text) < 0.05


@pytest.mark.parametrize("text", [SPACES, LETTERS])
def test_public_check_is_fast_on_long_runs(text):
    pub = Public(id="x", place="p", since="2026-10-27", name="n", word="w")
    pub.days["2026-10-27"] = [Line("saw", text)]
    t0 = time.perf_counter()
    pub.check()
    R.fine_coords(pub.render())
    assert time.perf_counter() - t0 < 0.05


def test_clean_context_cuts_before_the_pattern():
    out = R.clean_context("x" * (R.CONTEXT_MAX + 50) + " 34.1234 134.5678")
    assert len(out) <= R.CONTEXT_MAX and "134.5678" not in out
    assert R.clean_context("畑は 34.1234, 134.5678 の所") == "畑は  の所"


@pytest.mark.parametrize(
    "text",
    [
        "34.123 134.456",
        "34.1234, 134.5678",
        "34.1234、134.5678",
        "34.1234 / 134.5678",
        "34.1234，134.5678",
        "-33.8688,151.2093",
        "34.1234   ,   134.5678",
    ],
)
def test_fine_coords_still_found(text):
    assert R.fine_coords(text) and R.FINE_COORD_RE.search(text)


@pytest.mark.parametrize(
    "text",
    ["090-1234-5678", "088-123-4567", "me@example.com", "a.b+c@mail.example.co.jp", "〒770-0001", "770-0001"],
)
def test_personal_still_found(text):
    assert R.PERSONAL_RE.search(text)
    assert R.PERSONAL_RE.search(f"連絡は {text} まで")


BIG = 64 * 1024


@pytest.mark.parametrize("text", ["<a" * (BIG // 2), "<" * BIG, "<a " * (BIG // 3) + ">"])
def test_html_re_is_fast(text):
    t0 = time.perf_counter()
    R.HTML_RE.search(text)
    assert time.perf_counter() - t0 < 0.05


@pytest.mark.parametrize(
    "text,hit",
    [
        ("<b>x</b>", True),
        ("a <a href='x'> b", True),
        ("<!-- c -->", True),
        ("</p>", True),
        ("<a < >", True),
        ("x > y <a", False),
        ("1 < 2 > 0", False),
        ("<3 >", False),
        ("> <img src=x>", True),
        ("<", False),
    ],
)
def test_html_re_still_finds_the_same(text, hit):
    assert bool(R.HTML_RE.search(text)) is hit


def test_line_and_confidence_are_fast_on_long_runs():
    for s in ("- a: x" + " " * BIG + "y", "- a: " + " → farmer: wrong (x" * (BIG // 20)):
        t0 = time.perf_counter()
        Line.parse(s)
        assert time.perf_counter() - t0 < 0.05
    t0 = time.perf_counter()
    R.CONFIDENCE_RE.search("x" + " " * BIG + "y")
    R.CONFIDENCE_RE.search("\n" * BIG)
    assert time.perf_counter() - t0 < 0.05


def test_line_parse_still_reads_the_same():
    l = Line.parse("- plants: オギ  [0.70]  → farmer: wrong (ススキ (たぶん))")
    assert (l.key, l.text, l.confidence, l.verdict, l.reason) == (
        "plants",
        "オギ",
        0.7,
        "wrong",
        "ススキ (たぶん)",
    )
    # 本人の言葉の key（saw など）の行は、全部を文と読む（検-052）。判定の読みは読みの key で見る
    l = Line.parse("- emerging: 芽   → farmer: right")
    assert (l.text, l.verdict, l.reason) == ("芽", "right", None)
    assert Line.parse("- saw: a → b").text == "a → b"


def test_fine_coords_with_many_spaces_between():
    assert R.fine_coords("34.1234" + " " * 20 + "134.5678")
    assert R.fine_coords("34.1234" + " " * 12 + "," + " " * 12 + "134.5678")
    t0 = time.perf_counter()
    R.fine_coords("1.234" + " " * 16000)
    R.FINE_COORD_RE.search(" ".join(["1.234"] * 16000))
    assert time.perf_counter() - t0 < 0.05


@pytest.mark.parametrize(
    "text", ["## x" + " " * BIG + "y", "## x" + " \t" * (BIG // 2) + "y", "## " + "a " * (BIG // 2)]
)
def test_heading_re_is_fast(text):
    t0 = time.perf_counter()
    list(R.HEADING_RE.finditer(text))
    R.split_sections(text)
    assert time.perf_counter() - t0 < 0.05


def test_heading_re_still_reads_the_same():
    body = "## Reading (claude-x)  \n- a: b\n\n##   \n## a b \t\n  \n- c: d\n"
    assert [(m.span(), m["title"]) for m in R.HEADING_RE.finditer(body)] == [
        ((0, 23), "Reading (claude-x)"),
        ((32, 37), " "),
        ((38, 49), "a b"),
    ]
