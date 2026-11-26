"""公開の下書きは place_level（seed.toml）より細かい場所の行を入れない（検-042）。

段ごとの表（入る / 外れる）:
- prefecture: place_name（大字までの住所）と parcel（筆ポリゴン）が外れる
- city（既定）: place_name と parcel が外れる
- oaza: place_name は入る。parcel は外れる
地物への距離と方角（hazard、history の行）は、どの段より細かいかが文書から決まらないので、どの段でも外さない。
"""

import pytest

from seed import cli
from seed.records import Line, Observation
from seed.settings import Settings

DATA = [
    Line("place_name", "徳島県吉野川市 山川町（出典: 国土地理院 逆ジオコーダ、確認日 2026-11-05）"),
    Line("parcel", "筆の中、id 0000-aaaa（出典: 筆ポリゴン、確認日 2026-11-05）"),
    Line("hazard", "断層まで 1.2 km 北東（出典: 国土地理院 活断層図、確認日 2026-11-05）"),
    Line("history", "古墳まで 0.8 km 南（出典: OSM、確認日 2026-11-05）"),
    Line("geology", "砂岩（出典: 産総研、確認日 2026-11-05）"),
]


def keys(level: str) -> list[str]:
    st = Settings(place_level=level, language="ja")
    obs = Observation(date="2026-11-05", time="14:21:07", language="ja")
    obs.data = list(DATA)
    obs.record = [Line("did", "見ただけ")]
    pub = cli.make_public(st, [obs], public_id="a-1", place="徳島県", word="畑。", photos=[])
    return [l.key for l in pub.days["2026-11-05"]]


@pytest.mark.parametrize(
    ("level", "inside", "outside"),
    [
        ("prefecture", ["hazard", "history", "geology", "did"], ["place_name", "parcel"]),
        ("city", ["hazard", "history", "geology", "did"], ["place_name", "parcel"]),
        ("oaza", ["place_name", "hazard", "history", "geology", "did"], ["parcel"]),
    ],
)
def test_lines_by_place_level(level, inside, outside):
    got = keys(level)
    for k in inside:
        assert k in got
    for k in outside:
        assert k not in got


def test_default_is_city():
    assert Settings().place_level == "city"
    assert "place_name" not in keys(Settings().place_level)
