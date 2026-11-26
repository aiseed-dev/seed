# SPDX-License-Identifier: AGPL-3.0-or-later
"""前書きの YAML の錨と別名、前書きの大きさの上限（検-038）。"""

from __future__ import annotations

import time
import tracemalloc
from pathlib import Path

import pytest
import yaml

from seed import records as R
from seed.records import Observation, Public

ROOT = Path(__file__).resolve().parents[1]


def _bomb(levels: int) -> str:
    """一段ごとに 10 倍に膨らむ別名の前書き。"""
    rows = ['a0: &a0 ["x","x","x","x","x","x","x","x","x","x"]']
    for i in range(1, levels):
        rows.append(f"a{i}: &a{i} [" + ",".join([f"*a{i - 1}"] * 10) + "]")
    return "---\n" + "\n".join(rows) + "\n---\n\n## Reading (none)\n"


@pytest.mark.parametrize("levels", [6, 9])
def test_alias_bomb_is_refused_fast_and_small(levels):
    text = _bomb(levels)
    tracemalloc.start()
    t0 = time.perf_counter()
    with pytest.raises(yaml.YAMLError):
        R.split_front(text)
    took = time.perf_counter() - t0
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert took < 0.1
    assert peak < 1_000_000


@pytest.mark.parametrize("cls", [Observation, Public])
def test_alias_bomb_in_records_is_a_shape_error(cls):
    with pytest.raises(yaml.YAMLError):
        cls.parse(_bomb(6))


def test_a_lone_anchor_or_alias_is_refused():
    with pytest.raises(yaml.YAMLError):
        R.split_front("---\ndate: &d '2026-10-27'\n---\n")
    with pytest.raises(yaml.YAMLError):
        R.split_front("---\na: &x [1]\nb: *x\n---\n")


def test_front_size_limit():
    big = "---\nnote: '" + "x" * R.FRONT_MAX + "'\n---\n"
    with pytest.raises(yaml.YAMLError):
        R.split_front(big)
    ok = "---\nnote: '" + "x" * (R.FRONT_MAX - 20) + "'\n---\n"
    assert len(R.split_front(ok)[0]["note"]) == R.FRONT_MAX - 20


def test_plain_fronts_read_as_before():
    """sample/ と handbooks/ の前書きは、別名の無い今の読み方と同じに読める。"""
    paths = sorted((ROOT / "sample").rglob("*.md")) + sorted((ROOT / "handbooks").rglob("SKILL.md"))
    seen = 0
    for p in paths:
        text = p.read_text(encoding="utf-8")
        m = R.FRONT_RE.match(text)
        if not m:
            continue
        front, body = R.split_front(text)
        assert front == R._plain(yaml.safe_load(m["front"]) or {}), p
        assert body == m["body"]
        seen += 1
    assert seen > 10
    front, _ = R.split_front(
        "---\ndate: 2026-10-27\nphotos: [a.jpg, b.jpg]\nloc: {center: [34.1, 134.5]}\n---\n"
    )
    assert front == {"date": "2026-10-27", "photos": ["a.jpg", "b.jpg"], "loc": {"center": [34.1, 134.5]}}


@pytest.mark.parametrize(
    "front",
    [
        "a: " + "[" * 3000 + "]" * 3000,
        "a: " + "{a: " * 3000 + "1" + "}" * 3000,
        "a: " + "[" * 300 + "]" * 300,
        "\n".join("  " * i + "a:" for i in range(400)) + " 1",
    ],
)
def test_deep_nesting_is_a_shape_error(front):
    with pytest.raises(yaml.YAMLError):
        R.split_front("---\n" + front + "\n---\n")
    with pytest.raises(yaml.YAMLError):
        Observation.parse("---\ndate: '2026-10-27'\ntime: '12:00:00'\n" + front + "\n---\n")


def test_nesting_within_the_limit_reads_and_writes_back():
    deep = "[" * R.FRONT_DEPTH + "]" * R.FRONT_DEPTH  # 上の段の dict と合わせて FRONT_DEPTH + 1 段
    with pytest.raises(yaml.YAMLError):
        R.split_front("---\na: " + deep + "\n---\n")
    ok = "[" * (R.FRONT_DEPTH - 1) + "]" * (R.FRONT_DEPTH - 1)
    front, _ = R.split_front("---\na: " + ok + "\n---\n")
    assert R.split_front(R.render_front(front))[0] == front


def test_sample_and_handbooks_are_within_the_depth():
    for p in sorted((ROOT / "sample").rglob("*.md")) + sorted((ROOT / "handbooks").rglob("SKILL.md")):
        R.split_front(p.read_text(encoding="utf-8"))
