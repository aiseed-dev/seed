# SPDX-License-Identifier: AGPL-3.0-or-later
"""形の違う入力で落ちない（検-063 の 1、2、3。検-067 の 3）: 筆の形、sam_concepts.md、hypotheses.md の Expect、計画の絵の時期。"""

from __future__ import annotations

import pytest

from seed import checks, concepts, fieldctx, grow, local, walk
from seed.records import Folder, Hypotheses, Line, Observation

W, S, E, N = 134.4450, 34.0800, 134.4454, 34.0803


def entries():
    return [
        {"file": "100000", "time": "10:00:00", "lat": N - 0.00002, "lon": W + 0.00002, "facing": None},
        {"file": "101000", "time": "10:10:00", "lat": (S + N) / 2, "lon": (W + E) / 2, "facing": None},
    ]


# ---------------------------------------------------------------- 1 筆の形


def test_parcel_with_heights_reads_like_two_numbers(tmp_path):
    flat = {"type": "Polygon", "coordinates": [[[W, S], [E, S], [E, N], [W, N], [W, S]]]}
    high = {
        "type": "Polygon",
        "coordinates": [[[W, S, 12.0], [E, S, 12.5], [E, N, 13], [W, N, 12], [W, S, 12.0]]],
    }
    walk.save_parcel(tmp_path, flat)
    want = walk.labels(entries(), walk.parcels(tmp_path))
    walk.save_parcel(tmp_path, high)
    rings = walk.parcels(tmp_path)
    assert walk.labels(entries(), rings) == want
    assert "farm parcel" in walk.frame_note(entries(), rings)


def test_inside_and_outside_take_the_first_two_numbers():
    ring = [[W, S, 1.0], [E, S, 1.0], [E, N, 1.0], [W, N, 1.0]]
    assert walk.inside((W + E) / 2, (S + N) / 2, ring)
    assert walk.outside((W + E) / 2, S - 0.0003, ring)[1] == "S"


@pytest.mark.parametrize(
    "geom",
    [
        {"type": "Polygon"},  # coordinates が無い
        {"type": "Polygon", "coordinates": [[[W], [E, S]]]},  # 数が一つの点
        {"type": "Polygon", "coordinates": [[["a", "b"], [E, S], [E, N]]]},
        {"type": "Polygon", "coordinates": "x"},
        {"type": "MultiPolygon", "coordinates": [[]]},
        {"type": "Polygon", "coordinates": [[[W, S], [E, S], [E, N], [W, N]]], "extra": 1, "bbox": None}
        | {"coordinates": [[[True, None]]]},
    ],
)
def test_parcel_of_another_shape_is_unreadable(tmp_path, geom):
    walk.save_parcel(tmp_path, geom)
    with pytest.raises(walk.ParcelUnreadable):
        walk.parcels(tmp_path)


def test_fieldctx_says_one_line_and_goes_on_without_the_parcel(tmp_path, capsys, monkeypatch):
    folder = Folder(tmp_path)
    walk.save_parcel(tmp_path, {"type": "Polygon"})
    monkeypatch.setattr(fieldctx, "walk_entries", lambda folder, obs: entries())
    obs = Observation(date="2026-11-26", time="10:00:00", language="ja")
    out = fieldctx.lines(folder, obs)
    assert any("the area the walk covered" in x for x in out)  # 筆の形が無い物として、歩いた広がりで
    err = capsys.readouterr().err
    assert walk.PARCEL_FILE in err and len(err.strip().splitlines()) == 1


# ---------------------------------------------------------------- 2 sam_concepts.md


def test_shared_concepts_skip_lines_whose_counts_are_not_numbers(tmp_path):
    folder = Folder(tmp_path)
    (tmp_path / concepts.SHARED_FILE).write_text(
        "## Concepts\n"
        "- concept: yellow flower clusters | for: Solidago altissima | right: 3 | wrong: 0 | last reason: -\n"
        "- concept: reed | for: Miscanthus sacchariflorus | right: 三 | wrong: 1 | last reason: -\n",
        encoding="utf-8",
    )
    shared = concepts.SharedConcepts.load(folder)
    assert [e.noun for e in shared.entries] == ["yellow flower clusters"]
    assert shared.best("Solidago altissima") == "yellow flower clusters"
    shared.tally("leaf", "Solidago altissima", "right")
    shared.save()
    text = (tmp_path / concepts.SHARED_FILE).read_text(encoding="utf-8")
    assert "right: 三" in text  # 読めない本人の行は、書き直しても消えない
    assert "- concept: leaf | for: Solidago altissima | right: 1" in text


def test_from_line_still_refuses_counts_that_are_not_numbers():
    with pytest.raises(ValueError):
        concepts.SharedEntry.from_line(Line("concept", "reed | for: x | right: 三 | wrong: 0"))


# ---------------------------------------------------------------- 3 hypotheses.md の Expect


def test_expect_keeps_lines_whose_key_is_not_h_number(tmp_path, monkeypatch):
    folder = Folder(tmp_path)
    h = Hypotheses(language="ja")
    h.add("微高地にある（出典: 本人）")
    h.add("低い氾濫原")
    h.expect = [Line("note", "本人のメモの行"), Line("h2", "holds: a; fails: b; visible: no")]
    h.write(folder.hypotheses)

    def ask(folder, system, user, schema, model=None):
        return {"lines": [{"key": "h1", "holds": "x", "fails": "y", "visible": True, "confidence": 0.5}]}, "m"

    monkeypatch.setattr(local, "ask", ask)
    got = checks.expect(folder)  # 前は並べ替えの int() で ValueError
    # h<数> でない本人の行は、records.Hypotheses.set_expect が後ろに元の並びで残す
    assert [l.key for l in got.expect] == ["h1", "h2", "note"]
    checks.expect(folder)  # もう一度書いても、本人の行は二重にならない
    again = Hypotheses.read(folder.hypotheses)
    assert [l.key for l in again.expect] == ["h1", "h2", "note"]
    assert folder.hypotheses.read_text(encoding="utf-8").count("本人のメモの行") == 1


def test_check_answers_sort_with_other_keys():
    items = {"h10": ("a", "b"), "h2": ("a", "b"), "x1": ("a", "b")}
    payload = {
        "lines": [{"key": k, "result": "agrees", "seen": "s", "confidence": 0.5} for k in ("x1", "h10", "h2")]
    }
    assert [l.key for l in checks.parse_check(payload, items)] == ["h2", "h10", "x1"]


# ---------------------------------------------------------------- 検-067 の 3 計画の絵の時期


@pytest.mark.parametrize("when", ["2026-11\n", "2026-11\r", "2026-11 ", "2026-13"])
def test_when_with_a_trailing_newline_is_refused(when):
    """値は _str で端を落としてから見るが、形そのものも終わりの改行を通さない（検-010 の残り）。"""
    assert not grow.WHEN_RE.match(when)
    assert grow.WHEN_RE.match("2026-11")
