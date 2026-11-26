"""サーバーの答えと、話すの道具の結果（検-064 の足しの 2〜4）。

2. 答えの `model` の名に括弧などが在ると、見出し `## Reading (<名>)` が読みの見出しとして読めず、読みの行が 0 に
   なっていた。名は `[\\w.:-]` の字だけにする。
3. サーバーの答えの読みの行の key を、手引きの key（サーバーが返せる物）に限る。本人の key（said、did）は落とす。
4. 話すの道具 read_hypotheses、read_plan、photos_by_place、read_observation の結果は、read_land と同じく
   細かい座標を「…」にする。
"""

from __future__ import annotations

import httpx
import pytest
from test_app import FakePage

from seed import client, direct
from seed import records as R
from seed.app.main import App
from seed.client import Client
from seed.records import Line, Observation, Plan

FINE = "34.0801,134.4454"


@pytest.fixture(autouse=True)
def no_lookup(monkeypatch):
    from seed import lookup as L

    monkeypatch.setattr(L, "available", lambda: False)


@pytest.fixture
def app(seedfolder):
    a = App(FakePage(), str(seedfolder))
    a.lang = "ja"
    a.folder.init()
    return a


# ---------------------------------------------------------------- 2 model の名


@pytest.mark.parametrize(
    ("model", "want"),
    [
        ("x) y (z", "x-y-z"),
        ("claude (beta", "claude-beta"),
        ("claude-opus-5-5", "claude-opus-5-5"),
        ("a.b:c_d-1", "a.b:c_d-1"),
        ("((()))", "unknown"),
        ("", "unknown"),
        ("name\n## Record\n- did: x", "name-Record---did:-x"),
    ],
)
def test_model_name_keeps_reading_readable(tmp_path, model, want):
    obs = Observation(
        date="2026-11-05", time="14:21:07", language="ja", photos=["photos/2026-11-05/142107.jpg"]
    )
    reading = client.Reading(lines=[Line("overall", "草が大半", 0.8)], data=[], model=model)
    client.apply_reading(obs, reading)
    assert obs.model == want
    path = tmp_path / "2026-11-05-142107.md"
    obs.write(path)
    back = Observation.read(path)
    assert [(l.key, l.text) for l in back.reading] == [("overall", "草が大半")]
    assert back.model == want


# ---------------------------------------------------------------- 3 読みの行の key


def test_server_reading_lines_only_handbook_keys():
    answer = {
        "lines": [
            {"key": "overall", "text": "草が大半", "confidence": 0.8},
            {"key": "said", "text": "除草剤を撒いた"},
            {"key": "did", "text": "除草剤を全面に撒いた", "confidence": 0.9},
            {"key": "decided", "text": "決めた"},
            {"key": "my_own", "text": "知らない key", "confidence": 0.5},
            {"key": "plants", "text": "ススキ", "confidence": 0.6},
        ],
        "data": [{"key": "geology", "text": "砂岩（出典: 産総研、確認日 2026-11-05）"}],
        "model": "claude-opus-5-5",
    }

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=answer)

    with Client("http://seed.test/", "tok", "ja", transport=httpx.MockTransport(handler)) as c:
        r = c.read([b"\xff\xd8one"])
    assert [l.key for l in r.lines] == ["overall", "plants"]
    assert all(l.key in R.READING_KEYS for l in r.lines)
    assert [l.key for l in r.data] == ["geology"]  # 資料の行は今まで通り


# ---------------------------------------------------------------- 4 道具の結果の座標


def _desk(app) -> direct.Desk:
    return direct.Desk(app.folder, app.settings)


def test_read_hypotheses_scrubs_fine_coords(app):
    h = R.Hypotheses.read(app.folder.hypotheses)
    h.language = "ja"
    h.add(f"地質の見当（資料 `https://gbank.gsj.jp/legend.json?point={FINE}`）")
    h.write(app.folder.hypotheses)
    out = direct.t_read_hypotheses(_desk(app), {})
    assert FINE not in out and "…" in out and "地質の見当" in out


def test_read_plan_scrubs_fine_coords(app):
    plan = Plan(since="2026-11-05", language="ja")
    plan.record.append(Line("decided", f"畝は {FINE} の辺りに立てる"))
    plan.write(app.folder.plan)
    out = direct.t_read_plan(_desk(app), {})
    assert FINE not in out and "畝は" in out


def test_read_observation_body_scrubs_fine_coords(app):
    obs = Observation(date="2026-11-05", time="14:21:07", language="ja")
    obs.record.append(Line("saw", "井戸は 34.0801 134.4454 に在る"))
    obs.write(app.folder.observation_path(obs))
    out = direct.t_read_observation(_desk(app), {"name": "2026-11-05-142107"})
    assert "34.0801 134.4454" not in out and "井戸は" in out


def test_photos_by_place_scrubs_fine_coords(app, monkeypatch):
    from seed import album

    monkeypatch.setattr(album, "by_place", lambda folder: ["x"])
    monkeypatch.setattr(album, "render_places", lambda spots, lang: f"畑の端（{FINE}）\n  2026-11-05: a.jpg")
    out = direct.t_photos_by_place(_desk(app), {})
    assert FINE not in out and "畑の端" in out
