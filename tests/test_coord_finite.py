# SPDX-License-Identifier: AGPL-3.0-or-later
"""公開の coord と観察の座標は、有限の数で、緯度 ±90、経度 ±180 の中だけ（検-043）。"""

from __future__ import annotations

import pytest

from seed.records import Observation, Public

PUB = """---
id: x
place: p
coord: {coord}
since: '2026-10-27'
name: n
word: w
---
"""
OBS = """---
date: '2026-10-27'
time: '12:17:01'
photos: []
location:
  center: {center}
  points: 1
---

## Reading (none)
"""
BAD = ["[.inf, .inf]", "[.nan, 134.5]", "[34.1, -.inf]", "[91.0, 134.5]", "[34.1, 181.0]"]


@pytest.mark.parametrize("coord", BAD)
def test_public_parse_refuses_bad_coord(coord):
    with pytest.raises(ValueError):
        Public.parse(PUB.format(coord=coord))


@pytest.mark.parametrize("coord", [[float("inf")] * 2, [float("nan"), 134.5], [91.0, 134.5], [34.1, -181.0]])
def test_public_check_refuses_bad_coord(coord):
    pub = Public(id="x", place="p", since="2026-10-27", name="n", word="w", coord=coord)
    assert any("coord" in b for b in pub.check())


def test_good_coord_passes():
    pub = Public.parse(PUB.format(coord="[34.08, 134.45]"))
    assert pub.coord == [34.08, 134.45] and pub.check() == []
    assert Public.parse(PUB.format(coord="[-90.0, 180.0]")).check() == []


@pytest.mark.parametrize("center", BAD)
def test_observation_refuses_bad_center(center):
    with pytest.raises(ValueError):
        Observation.parse(OBS.format(center=center))


def test_observation_good_center():
    obs = Observation.parse(OBS.format(center="[34.0801, 134.4454]"))
    assert obs.location["center"] == [34.0801, 134.4454]


@pytest.mark.parametrize("c", [["33.9", 133], [True, 1], [33.9, False], [None, 133.0], ["a", "b"]])
def test_coord_ok_takes_only_numbers(c):
    from seed.records import coord_ok

    assert not coord_ok(c)


@pytest.mark.parametrize("center", ["['33.9', 133]", "[true, 1]", "[33.9, null]"])
def test_observation_refuses_center_that_is_not_numbers(center):
    with pytest.raises(ValueError):
        Observation.parse(OBS.format(center=center))


def test_public_parse_still_turns_text_numbers_into_numbers():
    """公開の coord は、今まで通り字の数も数に直して読む（parse の動きは変えない）。"""
    pub = Public.parse(PUB.format(coord="['33.91', '133.5']"))
    assert pub.coord == [33.91, 133.5] and pub.check() == []


def test_public_check_refuses_text_coord_made_directly():
    pub = Public(id="x", place="p", since="2026-10-27", name="n", word="w", coord=["33.9", 133])
    assert any("coord" in b for b in pub.check())
