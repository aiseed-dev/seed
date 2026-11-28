# SPDX-License-Identifier: AGPL-3.0-or-later
"""分けて送った写真の束を、先の束の観察に足す（POST /api/photos の observation の欄）。A2。"""

from __future__ import annotations

import datetime as dt

import pytest
from fastapi.testclient import TestClient
from test_hold_a2_app import URL, app_token, enrol, jpeg, make

from seed import records as R
from seed.hold import decode as D
from seed.hold import receive as RC

EARLY = dt.datetime(2026, 11, 5, 14, 21, 7)


def timed_decode(raw, kind, **kw):
    """写真の中の印で撮った時を変える（late は 1 時間後）。"""
    when = EARLY + dt.timedelta(hours=1) if b"late" in raw else EARLY
    return D.Decoded("jpeg", 4, 4, when, None, None, b"\xff\xd8small")


def send(c, t, photos, observation=None):
    files = [("photos", (f"{i}.jpg", p, "image/jpeg")) for i, p in enumerate(photos)]
    data = {"record": "", "language": "ja"}
    if observation is not None:
        data["observation"] = observation
    return c.post("/api/photos", headers={"Authorization": f"Bearer {t}"}, files=files, data=data)


@pytest.fixture
def two(tmp_path, monkeypatch):
    monkeypatch.setattr(RC.D, "decode", timed_decode)
    app, ctx = make(tmp_path)
    ca, cb = TestClient(app, base_url=URL), TestClient(app, base_url=URL)
    a, ka = enrol(ca, ctx, "あ")
    b, kb = enrol(cb, ctx, "び")
    return ctx, (a, ca, app_token(ca, ka)), (b, cb, app_token(cb, kb))


def _obs(ctx, pid, name) -> R.Observation:
    return R.Observation.read(ctx.people.folder(pid) / "observations" / f"{name}.md")


def test_two_bundles_land_in_one_observation(two):
    ctx, (a, ca, ta), _ = two
    first = send(ca, ta, [jpeg()]).json()
    second = send(ca, ta, [jpeg(b"late")], first["observation"]).json()
    assert second["observation"] == first["observation"]
    obs = _obs(ctx, a, first["observation"])
    assert obs.photos == [first["files"][0]["name"], second["files"][0]["name"]]
    assert sorted(p.name for p in (ctx.people.folder(a) / "observations").glob("*.md")) == [
        f"{first['observation']}.md"
    ]


def test_another_persons_observation_name_cannot_be_joined(two):
    ctx, (a, ca, ta), (b, cb, tb) = two
    theirs = send(cb, tb, [jpeg()]).json()["observation"]
    mine = send(ca, ta, [jpeg(b"late")], theirs).json()
    assert mine["observation"] != theirs  # 自分のフォルダーに新しく作る
    assert _obs(ctx, b, theirs).photos == ["photos/2026-11-05/142107.jpg"]
    assert not (ctx.people.folder(a) / "observations" / f"{theirs}.md").exists()


def test_old_or_odd_names_make_a_new_observation(two, monkeypatch):
    ctx, (a, ca, ta), _ = two
    first = send(ca, ta, [jpeg()]).json()["observation"]
    for odd in ("../x", "2026-11-05", "nope", first + ".md"):
        got = send(ca, ta, [jpeg(b"late" + odd.encode())], odd)
        assert got.status_code == 200 and got.json()["observation"] != first
    # 作ってから 10 分を過ぎた物にも足さない
    ctx.made_observations[a][first] -= RC.JOIN_LIFE + 1
    got = send(ca, ta, [jpeg(b"late-again")], first).json()
    assert got["observation"] != first
    assert len(_obs(ctx, a, first).photos) == 1
    # 受け口が作っていない観察（Claude や本人が書いた物）にも足さない
    other = "2026-11-01-080000"
    (ctx.people.folder(a) / "observations" / f"{other}.md").write_text(
        R.Observation(date="2026-11-01", time="08:00:00").render()
    )
    got = send(ca, ta, [jpeg(b"late-3")], other).json()
    assert got["observation"] != other


def test_a_bundle_added_to_an_existing_observation_can_be_joined_next(two):
    """初めの束が同じ秒の在る観察に足された時も、次の束はその観察に載る。"""
    ctx, (a, ca, ta), _ = two
    name = "2026-11-05-142107"
    (ctx.people.folder(a) / "observations").mkdir(exist_ok=True)
    (ctx.people.folder(a) / "observations" / f"{name}.md").write_text(
        R.Observation(date="2026-11-05", time="14:21:07").render()
    )
    first = send(ca, ta, [jpeg()]).json()
    assert first["observation"] == name  # 同じ秒の在る観察に足された
    second = send(ca, ta, [jpeg(b"late")], name).json()
    assert second["observation"] == name
    assert len(_obs(ctx, a, name).photos) == 2


def test_delete_forgets_the_answered_observations(two):
    import seed.hold.app as A

    ctx, (a, ca, ta), (b, cb, tb) = two
    send(ca, ta, [jpeg()])
    send(cb, tb, [jpeg()])
    assert a in ctx.made_observations and b in ctx.made_observations
    A.forget_elsewhere(ctx, None)(a)
    assert a not in ctx.made_observations and b in ctx.made_observations
