# SPDX-License-Identifier: AGPL-3.0-or-later
"""検-056（前書きを書く時の上限、記録の書き込みを置き換えで）と検-051（写真の道の制御の字、畑の物を一行に）。"""

import os
import stat

import pytest

from seed import fieldctx
from seed import records as R
from seed.records import Folder, Line, Observation, Plan, photo_path_ok

# ---------------------------------------------------------------- 前書きを書く時も、読む時と同じ上限


def test_long_season_is_not_written(tmp_path):
    path = tmp_path / "plan.md"
    plan = Plan.new("ja", season="春", today="2026-11-05")
    plan.write(path)
    before = path.read_text(encoding="utf-8")
    plan.season = "長い" * (R.FRONT_MAX // 3)
    with pytest.raises(ValueError):
        plan.write(path)
    assert path.read_text(encoding="utf-8") == before
    assert Plan.read(path).season == "春"


def test_deep_front_is_not_written():
    deep: object = "x"
    for _ in range(R.FRONT_DEPTH + 1):
        deep = {"a": deep}
    with pytest.raises(ValueError):
        R.render_front({"since": "2026-11-05", "deep": deep})
    ok: object = "x"
    for _ in range(R.FRONT_DEPTH - 1):
        ok = {"a": ok}
    text = R.render_front({"deep": ok})  # 上の段と合わせて FRONT_DEPTH 段は書けて、読める
    assert R.split_front(text + "body")[0]["deep"]


def test_same_object_twice_in_front_reads_back():
    shared = [1, 2]
    text = R.render_front({"a": shared, "b": shared})  # 錨と別名で書くと、読む側が断る
    assert R.split_front(text)[0] == {"a": [1, 2], "b": [1, 2]}


# ---------------------------------------------------------------- 記録の書き込みは、隣に書いてから置き換える


def _obs() -> Observation:
    obs = Observation(date="2026-11-05", time="14:21:07")
    obs.record = [Line("saw", "芽")]
    return obs


def test_bad_text_keeps_old_file(tmp_path):
    path = tmp_path / "o.md"
    obs = _obs()
    obs.write(path)
    before = path.read_text(encoding="utf-8")
    obs.record.append(Line("saw", "書けない字 \ud800"))
    with pytest.raises(UnicodeEncodeError):
        obs.write(path)
    assert path.read_text(encoding="utf-8") == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["o.md"]


def test_failed_replace_keeps_old_file_and_no_tmp(tmp_path, monkeypatch):
    path = tmp_path / "o.md"
    _obs().write(path)
    before = path.read_text(encoding="utf-8")
    obs = _obs()
    obs.record.append(Line("did", "刈った"))

    def boom(src, dst):
        raise OSError("止まった")

    monkeypatch.setattr(R.os, "replace", boom)
    with pytest.raises(OSError):
        obs.write(path)
    assert path.read_text(encoding="utf-8") == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["o.md"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX の許可")
def test_mode_is_kept_and_newline_is_lf(tmp_path):
    path = tmp_path / "o.md"
    _obs().write(path)
    os.chmod(path, 0o640)
    obs = _obs()
    obs.record.append(Line("did", "刈った"))
    obs.write(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert b"\r\n" not in path.read_bytes()
    assert Observation.read(path).record[-1].text == "刈った"


def test_place_write_is_replaced(tmp_path, monkeypatch):
    f = Folder(tmp_path / "f")
    f.init()
    f.add_place_data([Line("geology", "砂岩")])
    before = f.place.read_text(encoding="utf-8")
    monkeypatch.setattr(R.os, "replace", lambda s, d: (_ for _ in ()).throw(OSError("x")))
    with pytest.raises(OSError):
        f.add_place_data([Line("soil", "褐色")])
    assert f.place.read_text(encoding="utf-8") == before
    assert not [p for p in f.root.iterdir() if p.name.endswith(".tmp")]


# ---------------------------------------------------------------- 検-051: 写真の道と、Claude への依頼に添える畑の物


@pytest.mark.parametrize("ch", ["\n", "\r", "\x00", "\x1f", "\x7f", "\u2028", "\u2029", "\t"])
def test_photo_path_refuses_control(ch):
    assert not photo_path_ok(f"photos/2026-11-05/a{ch}b.jpg")
    assert photo_path_ok("photos/2026-11-05/ab.jpg")


def test_fieldctx_folds_front_values(tmp_path):
    f = Folder(tmp_path / "f")
    f.init()
    obs = Observation(date="2026-11-05", time="14:21:07")
    obs.coverage = {"草\n## 偽の見出し\n- 偽の行": 12.5}
    obs.cover_range = {"草\n## 偽の見出し\n- 偽の行": [10.0, 15.0]}
    obs.cover_model = "SAM\n## 偽"
    out = fieldctx.lines(f, obs)
    text = "\n".join(out)
    assert "\n## 偽" not in text and "\n- 偽の行" not in text
    assert "- 草 ## 偽の見出し - 偽の行: 12.5%（10.0〜15.0）" in out


@pytest.mark.skipif(os.name == "nt", reason="symlink")
def test_symlink_is_kept_and_target_is_written(tmp_path):
    disk = tmp_path / "disk"
    disk.mkdir()
    real = disk / "o.md"
    _obs().write(real)
    link = tmp_path / "o.md"
    link.symlink_to(real)
    obs = _obs()
    obs.record.append(Line("did", "刈った"))
    obs.write(link)
    assert link.is_symlink() and link.resolve() == real.resolve()
    assert Observation.read(real).record[-1].text == "刈った"
    assert sorted(p.name for p in disk.iterdir()) == ["o.md"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["disk", "o.md"]


@pytest.mark.skipif(os.name == "nt", reason="symlink")
def test_dangling_symlink_creates_target(tmp_path):
    disk = tmp_path / "disk"
    disk.mkdir()
    link = tmp_path / "o.md"
    link.symlink_to(disk / "o.md")
    _obs().write(link)
    assert link.is_symlink()
    assert Observation.read(disk / "o.md").record[-1].text == "芽"
