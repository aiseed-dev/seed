# SPDX-License-Identifier: AGPL-3.0-or-later
"""話すから打たれた seed の命令は、話すを始めた時の根の外へ届かない（検-055）。

local.py が話すの claude に SEED_TALK_ROOT（始めた時のプロジェクトのフォルダーを解いた道）を渡し、cli.py は
これが在る時だけ、--folder、観察の道、grow --render の道が根の外を指す物と、プロジェクトの一覧に届く
seed field add / use を断る。無い時（人が打つ時）は今まで通り。
"""

from __future__ import annotations

import json

import pytest
from test_grow import field, make_plan, scene  # noqa: F401 - fixture

from seed import cli, local
from seed import fields as fields_mod
from seed.records import Folder, Observation

ROOT = "SEED_TALK_ROOT"


@pytest.fixture
def two(seedfolder, tmp_path, photo, monkeypatch):
    """根 g1（畑 北）と、その外の g2。どちらにも観察が一つ。"""
    monkeypatch.delenv(ROOT, raising=False)
    g1, g2 = seedfolder, tmp_path / "g2"
    assert cli.main(["field", "new", "北", "--folder", str(g1)]) == 0
    assert cli.main(["observe", "--folder", str(g1 / "fields" / "北"), "--claude-code", str(photo)]) == 0
    assert cli.main(["observe", "--folder", str(g2), "--claude-code", str(photo)]) == 0
    return g1, g2


def obs_of(folder):
    return next((folder / "observations").glob("*.md"))


def talk_from(monkeypatch, root):
    monkeypatch.setenv(ROOT, str(root))


def test_talk_env_carries_the_root(tmp_path):
    (tmp_path / "seed.toml").write_text("", encoding="utf-8")
    north = tmp_path / "fields" / "north"
    north.mkdir(parents=True)
    assert local.talk_env(Folder(north, project=tmp_path))[ROOT] == str(tmp_path.resolve())
    assert local.talk_env(Folder(tmp_path))[ROOT] == str(tmp_path.resolve())


# 1. 観察の名に、根の外の .md の道


def test_observation_path_outside_the_root(two, monkeypatch, capsys):
    g1, g2 = two
    outside = obs_of(g2)
    before = outside.read_text(encoding="utf-8")
    north = str(g1 / "fields" / "北")
    talk_from(monkeypatch, g1)
    for args in (
        ["say", "--folder", north, str(outside), "note", "外へ"],
        ["mark", "--folder", north, str(outside), "overall", "right"],
        ["identify", "--folder", north, str(outside)],
        ["publish", "--folder", north, str(outside), "--id", "x", "--local"],
    ):
        assert cli.main(args) != 0, args
    assert outside.read_text(encoding="utf-8") == before
    assert "話すを始めたフォルダーの外" in capsys.readouterr().err
    # 根の中の道と、日-時刻の名は今まで通り
    inside = obs_of(g1 / "fields" / "北")
    assert cli.main(["say", "--folder", north, str(inside), "note", "中の道"]) == 0
    assert cli.main(["say", "--folder", north, inside.stem, "note", "名"]) == 0
    assert [l.text for l in Observation.read(inside).record][-2:] == ["中の道", "名"]


def test_observation_symlink_out_of_the_root(two, monkeypatch):
    g1, g2 = two
    link = g1 / "fields" / "北" / "observations" / "2026-01-01-000000.md"
    link.symlink_to(obs_of(g2))
    before = obs_of(g2).read_text(encoding="utf-8")
    talk_from(monkeypatch, g1)
    assert cli.main(["say", "--folder", str(g1 / "fields" / "北"), str(link), "note", "外へ"]) != 0
    assert obs_of(g2).read_text(encoding="utf-8") == before


def test_observation_path_outside_without_talk_is_as_before(two):
    g1, g2 = two
    assert cli.main(["say", "--folder", str(g1 / "fields" / "北"), str(obs_of(g2)), "note", "人"]) == 0
    assert Observation.read(obs_of(g2)).record[-1].text == "人"


# 2. field add / field use の、プロジェクトの一覧への読み替え


def test_field_add_and_use_of_project_list(two, monkeypatch, fields_in_tmp, capsys):
    g1, g2 = two
    assert cli.main(["project", "add", "other", str(g2)]) == 0
    before = fields_in_tmp.read_text(encoding="utf-8")
    talk_from(monkeypatch, g1)
    assert cli.main(["field", "add", "evil", str(g2), "--folder", str(g1)]) != 0
    assert cli.main(["field", "use", "other", "--folder", str(g1)]) != 0
    assert fields_in_tmp.read_text(encoding="utf-8") == before
    assert fields_mod.load_fields().current == ""
    # 同じプロジェクトの畑を替えるのは今まで通り
    assert cli.main(["field", "use", "北", "--folder", str(g1)]) == 0
    # 話すの外では今まで通り
    monkeypatch.delenv(ROOT)
    assert cli.main(["field", "use", "other", "--folder", str(g1)]) == 0
    assert fields_mod.load_fields().current == "other"


# 3. field new <名> --folder <根の外>


def test_field_new_with_folder_outside(two, monkeypatch, tmp_path):
    g1, _ = two
    other = tmp_path / "other"
    (other / "photos").mkdir(parents=True)
    talk_from(monkeypatch, g1)
    assert cli.main(["field", "new", "x", "--folder", str(other)]) != 0
    assert sorted(p.name for p in other.iterdir()) == ["photos"]
    monkeypatch.delenv(ROOT)
    assert cli.main(["field", "new", "x", "--folder", str(other)]) == 0
    assert (other / "fields" / "x").is_dir()


# 4. --folder に限りが無い


def test_folder_outside_the_root(two, monkeypatch, tmp_path, capsys):
    g1, _ = two
    out = tmp_path / "anywhere"
    talk_from(monkeypatch, g1)
    assert cli.main(["plan", "--folder", str(out), "--claude-code"]) != 0
    assert cli.main(["handbook", "use", "farm", "--folder", str(out)]) != 0
    assert not out.exists()
    assert "話すを始めたフォルダーの外" in capsys.readouterr().err
    sneaky = g1 / "fields" / "北" / "link"
    sneaky.symlink_to(tmp_path, target_is_directory=True)
    assert cli.main(["plan", "--folder", str(sneaky / "anywhere"), "--claude-code"]) != 0
    assert not out.exists()
    # 根とその下は今まで通り
    assert cli.main(["plan", "--folder", str(g1 / "fields" / "北"), "--claude-code"]) == 0
    monkeypatch.delenv(ROOT)
    assert cli.main(["plan", "--folder", str(out), "--claude-code"]) == 0
    assert (out / "seed.toml").is_file()


# 5. grow --render <根の外の JSON>


def test_grow_render_outside(field, monkeypatch, tmp_path):  # noqa: F811
    secret = tmp_path / "secret.json"
    secret.write_text(json.dumps({"scenes": [scene()]}, ensure_ascii=False), encoding="utf-8")
    talk_from(monkeypatch, field.root)
    assert cli.main(["grow", "--folder", str(field.root), "--render", str(secret)]) != 0
    assert not (field.root / "grow").exists()
    inside = field.root / "grow" / "2026-11-01" / "scenario.json"
    inside.parent.mkdir(parents=True)
    inside.write_bytes(secret.read_bytes())
    assert cli.main(["grow", "--folder", str(field.root), "--render", str(inside)]) == 0
    monkeypatch.delenv(ROOT)
    assert cli.main(["grow", "--folder", str(field.root), "--render", str(secret)]) == 0


# 6. publish --file と grow --draw --photo（根の外のファイルを読んでサーバーや描く機械へ送らない）


def test_publish_file_outside_the_root(two, monkeypatch, tmp_path, capsys):
    g1, g2 = two
    draft = g2 / "public" / "d1.md"  # 中身は見ない（送る所は差し替える）
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("---\nid: d1\n---\n", encoding="utf-8")
    called = []
    monkeypatch.setattr(cli, "publish_file", lambda st, p: called.append(p) or 0)
    talk_from(monkeypatch, g1)
    assert cli.main(["publish", "--folder", str(g1 / "fields" / "北"), "--file", str(draft)]) != 0
    assert called == []
    assert "話すを始めたフォルダーの外" in capsys.readouterr().err
    inside = g1 / "fields" / "北" / "public" / "d1.md"
    inside.parent.mkdir(parents=True, exist_ok=True)
    inside.write_bytes(draft.read_bytes())
    assert cli.main(["publish", "--folder", str(g1 / "fields" / "北"), "--file", str(inside)]) == 0
    monkeypatch.delenv(ROOT)
    assert cli.main(["publish", "--folder", str(g1 / "fields" / "北"), "--file", str(draft)]) == 0
    assert called == [inside, draft]


def test_grow_draw_photo_outside_the_root(field, monkeypatch, photo):  # noqa: F811
    from test_grow import PROMPT, fake_server

    from seed import draw

    monkeypatch.delenv(draw.ENV_URL, raising=False)
    day = field.root / "grow" / "2026-11-04"
    day.mkdir(parents=True)
    sc = scene(prompt=PROMPT)
    (day / "scenario.json").write_text(json.dumps({"language": "ja", "scenes": [sc]}), encoding="utf-8")
    calls: list = []
    monkeypatch.setattr(draw, "TRANSPORT", fake_server(calls))
    args = ["grow", "--folder", str(field.root), "--draw", "--server", "http://192.168.1.2:11435"]
    talk_from(monkeypatch, field.root)
    assert cli.main([*args, "--photo", str(photo)]) != 0  # photo は根の外（tmp/in/）
    assert calls == []
    inside = field.root / "photos" / "2026-11-05" / "142107.jpg"
    inside.parent.mkdir(parents=True)
    inside.write_bytes(photo.read_bytes())
    assert cli.main([*args, "--photo", str(inside)]) == 0
    assert len(calls) == 1
