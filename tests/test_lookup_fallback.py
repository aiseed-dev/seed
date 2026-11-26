# SPDX-License-Identifier: AGPL-3.0-or-later
"""照会: 箱の中でも、日本の照会元が土地の資料を返さなければ世界の資料を足す（検-050）。
届かなかった元は、その事が分かる一行にする（検-051）。外には問い合わせず、差し替えた元で。"""

from __future__ import annotations

import pytest

from seed import lookup as L
from seed.records import Line

SRC = "— 出典：国土地理院, https://x"


class Site:
    def __init__(self, lat=None, lon=None, country=""):
        self.lat, self.lon, self.country = lat, lon, country


def boom(s):
    raise RuntimeError("down")


def outside_japan():
    """箱の中で日本の外（ソウルなど）の時に、日本の照会元が返す答え（jp.py の「何も無い」の文）。"""
    return {
        "address_jp": lambda s: (
            [f"- `data` Address: none at this point (sea or outside Japan). {SRC}"],
            {"results": {}},
        ),
        "parcel_jp": lambda s: (
            [
                (
                    f"- `data` Parcel (筆ポリゴン): the field point lies in no parcel (land outside the 面積調査, "
                    f"such as a garden); within 100 m, 0 parcels. caveat. {SRC}"
                ),
                "- `reference` 全国農地ナビ: search the address above. — 農林水産省, https://map.maff.go.jp/",
            ],
            {"parcel": None},
        ),
        "elevation_jp": lambda s: ([f"- `data` Elevation: no value here in the GSI DEM. {SRC}"], {}),
        "landform_jp": lambda s: ([f"- `data` Landform: not mapped at this point. {SRC}"], {}),
        "geology_jp": lambda s: ([], {}),
        "faults_jp": lambda s: (
            [
                f"- `data` Active faults: no 活断層図 sheet covers this area (it maps the faults near cities only). {SRC}"
            ],
            {},
        ),
        "hazard_jp": lambda s: (
            [f"- `data` 洪水浸水想定区域: the field is outside; none within 1.0 km. {SRC}"],
            {},
        ),
        "soil_jp": lambda s: (
            [f"- `data` Soil type: the soil map has no tile here (outside its coverage). {SRC}"],
            {},
        ),
    }


def world_sources(asked):
    def mk(name, line):
        return lambda s: asked.append(name) or ([line], {})

    return {
        "elevation": mk(
            "elevation", "- `data` Elevation 38 m. — Open-Meteo elevation API (Copernicus DEM), https://z"
        ),
        "geology": mk(
            "geology",
            "- `data` Bedrock: granite (Jurassic; map scale large). — Macrostrat (CC BY 4.0), https://m",
        ),
        "soil": mk(
            "soil", "- `data` Soil pH (water): 0-5cm 5.8 (modelled, 250 m). — ISRIC SoilGrids 2.0, https://s"
        ),
        "historic": lambda s: ([], {}),
    }


def load(sources):
    return lambda: (
        Site,
        sources,
        {"elevation_jp": "国土地理院 標高API", "hazard_jp": "ハザードマップポータルサイト"},
    )


@pytest.fixture(autouse=True)
def _clear():
    L.clear_cache()
    yield
    L.clear_cache()


def test_box_but_not_japan_adds_world_sources(monkeypatch):
    asked = []
    monkeypatch.setattr(L, "_load", load({**outside_japan(), **world_sources(asked)}))
    assert L.in_japan(37.5665, 126.978)  # ソウルは箱の中
    keys = [x.key for x in L.data_lines(37.5665, 126.978)]
    assert sorted(asked) == ["elevation", "geology", "soil"]
    assert "geology" in keys and "soil" in keys and keys.count("elevation") == 2


@pytest.mark.parametrize("center", [(35.681, 139.767), (33.95, 133.28)])  # 東京、愛媛
def test_japan_unchanged(monkeypatch, center):
    asked = []
    jp = outside_japan()
    jp["address_jp"] = lambda s: (
        [f"- `data` Address: 東京都千代田区 丸の内一丁目 (市区町村コード 13101). {SRC}"],
        {"results": {"muniCd": "13101"}},
    )
    monkeypatch.setattr(L, "_load", load({**jp, **world_sources(asked)}))
    lines = L.data_lines(*center)
    assert asked == []  # 世界の粗い地図は引かない
    assert [x.key for x in lines] == [
        "place_name",
        "parcel",
        "parcel",
        "elevation",
        "landform",
        "hazard",
        "hazard",
        "soil",
    ]


def test_japan_by_elevation_alone_is_unchanged(monkeypatch):
    """住所の元が無くても、日本の DEM の値が在れば日本の中（今のテストの差し替えの形）。"""
    asked = []
    sources = {
        "elevation_jp": lambda s: ([f"- `data` Elevation 12 m (DEM: 5a). {SRC}"], {}),
        **world_sources(asked),
    }
    monkeypatch.setattr(L, "_load", load(sources))
    assert [x.key for x in L.data_lines(34.05, 134.25)] == ["elevation"] and asked == []


def test_failed_source_gives_not_reached_line(monkeypatch):
    sources = {
        "elevation_jp": lambda s: ([f"- `data` Elevation 12 m (DEM: 5a). {SRC}"], {}),
        "hazard_jp": boom,
    }
    monkeypatch.setattr(L, "_load", load(sources))
    en = L.data_lines(34.05, 134.25)
    ja = L.data_lines(34.05, 134.25, "ja")
    assert [x.key for x in en] == ["elevation", "hazard"]
    assert "not reached" in en[1].text.lower() and "ハザードマップポータルサイト" in en[1].text
    assert "届かなかった" in ja[1].text and "調べていない" in ja[1].text
    for x in en + ja:
        assert Line.parse(x.render()) == x and x.confidence is None


def test_not_reached_source_is_asked_again_next_time(monkeypatch):
    """届かなかった元は覚えたままにせず、次の照会で、その元だけを引き直す。届いた元は覚えた物を使う。"""
    asked = []
    state = {"hazard_up": False}

    def elevation(s):
        asked.append("elevation_jp")
        return [f"- `data` Elevation 12 m (DEM: 5a). {SRC}"], {}

    def hazard(s):
        asked.append("hazard_jp")
        if not state["hazard_up"]:
            raise RuntimeError("down")
        return [f"- `data` 洪水浸水想定区域: the field is outside; none within 1.0 km. {SRC}"], {}

    monkeypatch.setattr(L, "_load", load({"elevation_jp": elevation, "hazard_jp": hazard}))
    monkeypatch.setattr(L, "RETRY_SECONDS", 0)  # 引き直しの間（検-067 の 2）は test_r4_small_calls で見る
    first = L.data_lines(34.05, 134.25)
    assert "Not reached" in first[1].text
    assert sorted(asked) == ["elevation_jp", "hazard_jp"]
    asked.clear()
    still = L.data_lines(34.05, 134.25)  # まだ届かない: また引くが、届いた元は引かない
    assert asked == ["hazard_jp"] and "Not reached" in still[1].text
    asked.clear()
    state["hazard_up"] = True
    second = L.data_lines(34.05, 134.25)
    assert asked == ["hazard_jp"]
    assert [x.key for x in second] == ["elevation", "hazard"]
    assert all("Not reached" not in x.text for x in second)
    asked.clear()
    L.data_lines(34.05, 134.25)  # 全部届いた答えは 24 時間覚える
    assert asked == []


JP_SIGN = ("address_jp", "parcel_jp", "elevation_jp", "landform_jp", "geology_jp", "soil_jp")


def test_japan_all_unreached_adds_no_world_then_japan_lines(monkeypatch):
    """日本の中で、見分けに使う元が全部届かない時は、世界の資料を足さない。次に届けば日本の行だけ。"""
    asked = []
    state = {"up": False}
    good = outside_japan()
    good["address_jp"] = lambda s: (
        [f"- `data` Address: 東京都千代田区 丸の内一丁目 (市区町村コード 13101). {SRC}"],
        {"results": {"muniCd": "13101"}},
    )

    def flaky(name):
        return lambda s: good[name](s) if state["up"] else boom(s)

    jp = {**outside_japan(), **{n: flaky(n) for n in JP_SIGN}}
    monkeypatch.setattr(L, "_load", load({**jp, **world_sources(asked)}))
    monkeypatch.setattr(L, "RETRY_SECONDS", 0)  # 引き直しの間（検-067 の 2）は test_r4_small_calls で見る
    first = L.data_lines(35.681, 139.767)
    assert asked == []
    reached = [x for x in first if "Not reached" not in x.text]
    assert {x.key for x in reached} == {"hazard"}  # 見分けに使わない元（活断層図、ハザード）だけが届いた
    assert sum("Not reached" in x.text for x in first) == len(JP_SIGN)
    state["up"] = True
    second = L.data_lines(35.681, 139.767)
    assert asked == []
    assert all("Not reached" not in x.text for x in second)
    assert "place_name" in [x.key for x in second]
    assert not any("Open-Meteo" in x.text or "Macrostrat" in x.text or "SoilGrids" in x.text for x in second)


def test_some_unreached_rest_say_none_adds_world(monkeypatch):
    asked = []
    jp = outside_japan()
    # 住所の元が届かない時は日本の外と決めない（検-050 の残り）ので、住所は「無い」と答える
    jp["parcel_jp"] = boom
    jp["soil_jp"] = boom
    monkeypatch.setattr(L, "_load", load({**jp, **world_sources(asked)}))
    L.data_lines(37.5665, 126.978)
    assert sorted(asked) == ["elevation", "geology", "soil"]


def test_some_unreached_one_shows_japan_adds_no_world(monkeypatch):
    asked = []
    jp = outside_japan()
    jp["address_jp"] = boom
    jp["elevation_jp"] = lambda s: ([f"- `data` Elevation 12 m (DEM: 5a). {SRC}"], {})
    monkeypatch.setattr(L, "_load", load({**jp, **world_sources(asked)}))
    L.data_lines(34.05, 134.25)
    assert asked == []
