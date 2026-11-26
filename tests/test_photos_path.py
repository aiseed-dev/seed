# SPDX-License-Identifier: AGPL-3.0-or-later
"""観察の前書きの photos の道は、フォルダーの中を指す相対の道だけ（検-024）。"""

from __future__ import annotations

import pytest
from test_importfn import DAY, farm
from test_photos import make_jpeg

from seed import importfn, photos
from seed.records import Folder, Observation

OBS = """---
date: '2026-10-27'
time: '12:17:01'
photos:
- photos/2026-10-27/121701.jpg
- {path}
---

## Reading (none)
"""


@pytest.mark.parametrize(
    "path",
    [
        "/etc/passwd",
        "'C:\\Users\\x\\a.jpg'",
        "'C:a.jpg'",
        "'\\\\server\\share\\a.jpg'",
        "../outside.jpg",
        "photos/../../outside.jpg",
        "'photos\\2026-10-27\\a.jpg'",
    ],
)
def test_bad_photo_paths_are_refused(path):
    with pytest.raises(ValueError):
        Observation.parse(OBS.format(path=path))


@pytest.mark.parametrize(
    "path", ["photos/2026-10-27/121730.jpg", "observations/2026-10-27-121701.sam/1.jpg", "photos/a b.jpg"]
)
def test_relative_photo_paths_pass(path):
    obs = Observation.parse(OBS.format(path=path))
    assert obs.photos[1] == path


def _folder(tmp_path) -> tuple[Folder, Observation]:
    folder = Folder(tmp_path / "f")
    folder.init()
    make_jpeg(folder.root / "photos" / "2026-10-27" / "121701.jpg")
    make_jpeg(tmp_path / "outside.jpg")
    obs = Observation(date="2026-10-27", time="12:17:01", photos=["photos/2026-10-27/121701.jpg"])
    return folder, obs


@pytest.mark.parametrize("bad", ["../outside.jpg", "photos/../../outside.jpg"])
def test_photos_module_stays_in_the_folder(tmp_path, bad):
    folder, obs = _folder(tmp_path)
    assert len(photos.shrunk(folder, obs)) == 1
    obs.photos.append(bad)  # 読んだ後に足された道（読む所の確かめを通らない）
    with pytest.raises(photos.PhotoError):
        photos.shrunk(folder, obs)
    with pytest.raises(photos.PhotoError):
        photos.far_in(folder, obs)


def test_absolute_path_is_refused_by_photos_module(tmp_path):
    folder, obs = _folder(tmp_path)
    obs.photos.append(str(tmp_path / "outside.jpg"))
    with pytest.raises(photos.PhotoError):
        photos.shrunk(folder, obs)


def test_import_drops_photo_paths_not_in_the_table(tmp_path, seedfolder):
    src = farm(tmp_path)
    day = src / "records" / "uncut" / "2026-10-28.md"
    text = DAY.replace(
        "- photos/uncut/2026-10-28/121730-b.jpg\n",
        "- photos/uncut/2026-10-28/121730-b.jpg\n- ../../secret.jpg\n- /etc/hosts\n",
    )
    day.write_text(text, encoding="utf-8")
    seedfolder.mkdir(parents=True)
    f = Folder(seedfolder / "fields" / "uncut", project=seedfolder)
    f.init()
    rep = importfn.import_farm(src, {"uncut": f}, "ja")
    obs = Observation.read(f.observations / "2026-10-28-121701.md")
    assert obs.photos == ["photos/2026-10-28/121701.jpg", "photos/2026-10-28/121730.jpg"]
    # 落とした事は、元の一日を notes/ に残す今の知らせ方で分かる
    assert "records/uncut" in rep.kept
    kept = seedfolder / "notes" / "fieldnotes" / "records" / "uncut" / "2026-10-28.md"
    assert kept.read_text(encoding="utf-8") == text


def test_import_with_all_paths_in_the_table_keeps_nothing_extra(tmp_path, seedfolder):
    src = farm(tmp_path)
    seedfolder.mkdir(parents=True)
    f = Folder(seedfolder / "fields" / "uncut", project=seedfolder)
    f.init()
    rep = importfn.import_farm(src, {"uncut": f}, "ja")
    assert "records/uncut" not in rep.kept


@pytest.mark.parametrize("path", ["3", "null", "true", "{a: 1}", "[a.jpg]"])
def test_non_string_photo_is_refused(path):
    with pytest.raises(ValueError):
        Observation.parse(OBS.format(path=path))


def test_photo_path_ok_takes_only_strings():
    from seed.records import photo_path_ok

    assert not any(photo_path_ok(v) for v in (None, 3, 3.5, True, ["a.jpg"], b"a.jpg"))
    assert photo_path_ok("photos/2026-10-27/121701.jpg")


def test_sample_observations_still_read():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "sample"
    paths = sorted(root.rglob("observations/*.md"))
    assert paths
    for p in paths:
        Observation.read(p)


@pytest.mark.parametrize(
    "path", ["photos/2026-10-27/IMG..jpg", "photos/2026-10-27/a...b.jpg", "photos/..x/a.jpg"]
)
def test_dots_inside_a_name_pass(path):
    assert Observation.parse(OBS.format(path=path)).photos[1] == path


@pytest.mark.parametrize("path", ["a/../../x.jpg", "..", "photos/..", "../a"])
def test_dot_dot_part_is_refused(path):
    with pytest.raises(ValueError):
        Observation.parse(OBS.format(path=f"'{path}'"))


def test_import_keeps_going_past_an_observation_it_cannot_read(tmp_path, seedfolder):
    src = farm(tmp_path)
    seedfolder.mkdir(parents=True)
    f = Folder(seedfolder / "fields" / "uncut", project=seedfolder)
    f.init()
    f.observations.mkdir(parents=True, exist_ok=True)
    bad = f.observations / "2026-10-28-121701.md"
    text = "---\ndate: '2026-10-28'\ntime: '12:17:01'\nphotos: [/etc/hosts]\n---\n\n## Reading (none)\n"
    bad.write_text(text, encoding="utf-8")
    rep = importfn.import_farm(src, {"uncut": f}, "ja")
    assert bad.read_text(encoding="utf-8") == text  # 黙って上書きしない
    assert "records/uncut" in rep.kept
    assert (seedfolder / "notes" / "fieldnotes" / "records" / "uncut" / "2026-10-28.md").exists()
    assert (f.root / "hypotheses.md").exists()  # ほかの物は続けて入る


def test_import_keeps_going_past_a_day_it_cannot_read(tmp_path, seedfolder):
    src = farm(tmp_path)
    day = src / "records" / "uncut" / "2026-10-28.md"
    day.write_text("---\na: &x [1]\nb: *x\ndate: '2026-10-28'\n---\n", encoding="utf-8")
    seedfolder.mkdir(parents=True)
    f = Folder(seedfolder / "fields" / "uncut", project=seedfolder)
    f.init()
    rep = importfn.import_farm(src, {"uncut": f}, "ja")
    assert rep.observations == 0 and "records/uncut" in rep.kept
    kept = seedfolder / "notes" / "fieldnotes" / "records" / "uncut" / "2026-10-28.md"
    assert kept.read_text(encoding="utf-8") == day.read_text(encoding="utf-8")
