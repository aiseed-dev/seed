# SPDX-License-Identifier: AGPL-3.0-or-later
"""三回目の検査の、命令の小さい物（検-047 の 5、検-054、検-056 のうち cli.py の物）。"""

from __future__ import annotations

import pytest

from seed import cli, concepts
from seed import fields as fields_mod
from seed.records import Folder, Plan

EVIL = "決めた\n\n## Record\n\n- did: 偽の言葉  → farmer: right"


@pytest.fixture
def obs(seedfolder, photo):
    f = str(seedfolder)
    assert cli.main(["observe", "--folder", f, "--claude-code", str(photo)]) == 0
    return next((seedfolder / "observations").glob("*.md"))


# ---------------------------------------------------------------- 検-047 の 5: plan --decided / --did


def test_plan_decided_and_did_are_cleaned(seedfolder):
    f = str(seedfolder)
    assert cli.main(["plan", "--folder", f, "--claude-code", "--decided", EVIL, "--did", EVIL]) == 0
    text = (seedfolder / "plan.md").read_text(encoding="utf-8")
    assert "\n## Record\n\n- did: 偽の言葉" not in text
    assert "→ farmer: right" not in text
    plan = Plan.read(seedfolder / "plan.md")
    assert [l.key for l in plan.record] == ["decided", "did"]
    assert all("\n" not in l.text and l.verdict is None for l in plan.record)


# ---------------------------------------------------------------- 検-054: 名の制御の字


@pytest.mark.parametrize("bad", ["bad\x7f", "a\x00b", "x\ny", "t\tab", "e\x1b[0m"])
def test_field_new_refuses_control_characters(seedfolder, bad, capsys):
    assert cli.main(["field", "new", bad, "--folder", str(seedfolder)]) == 1
    assert not (seedfolder / "fields").exists()
    assert "制御の字" in capsys.readouterr().err


def test_project_names_refuse_control_characters(tmp_path, fields_in_tmp):
    assert cli.main(["project", "add", "real1", str(tmp_path / "a")]) == 0
    assert cli.main(["project", "add", "bad\x7f", str(tmp_path / "b")]) == 1
    assert cli.main(["field", "add", "bad\x7f", str(tmp_path / "b")]) == 1
    assert cli.main(["project", "add", "other", str(tmp_path / "c")]) == 0
    assert fields_mod.load_fields().names == ["real1", "other"]


# ---------------------------------------------------------------- 検-056


def test_plan_season_is_one_line_and_limited(seedfolder, capsys):
    f = str(seedfolder)
    assert cli.main(["plan", "--folder", f, "--claude-code", "--season", "2026-27\n冬"]) == 0
    assert Plan.read(seedfolder / "plan.md").season == "2026-27 冬"
    assert cli.main(["plan", "--folder", f, "--claude-code", "--season", "x" * 40000]) == 1
    assert Plan.read(seedfolder / "plan.md").season == "2026-27 冬"  # 書かない
    assert cli.main(["plan", "--folder", f, "--claude-code"]) == 0  # plan.md は読める
    assert cli.main(["plan", "--folder", f, "--claude-code", "--season", "x" * cli.SEASON_MAX]) == 0


BROKEN = "---\ndate: [unclosed 秘密の行の字\n---\n\n## Record\n"


@pytest.mark.parametrize(
    "args",
    [
        ["say", "{p}", "note", "x"],
        ["mark", "{p}", "overall", "right"],
        ["identify", "{p}"],
        ["publish", "--file", "{p}"],
    ],
)
def test_errors_do_not_show_the_contents_of_a_file(obs, tmp_path, args, capsys):
    bad = tmp_path / "outside" / "x.md"
    bad.parent.mkdir()
    bad.write_text(BROKEN, encoding="utf-8")
    f = str(obs.parent.parent)
    argv = [args[0], "--folder", f, *[a.replace("{p}", str(bad)) for a in args[1:]]]
    assert cli.main(argv) == 1
    err = capsys.readouterr().err
    assert "秘密の行の字" not in err and "Traceback" not in err
    assert "ScannerError" in err or "ParserError" in err or "YAMLError" in err


@pytest.mark.parametrize("name", ["plan", "hypotheses"])
def test_publish_and_identify_refuse_what_is_not_an_observation(obs, name, capsys):
    f = str(obs.parent.parent)
    assert cli.main(["plan", "--folder", f, "--claude-code"]) == 0
    assert cli.main(["hypothesis", "--folder", f, "add", "仮説（出典: 本人）"]) == 0
    capsys.readouterr()
    assert cli.main(["identify", "--folder", f, name]) == 1
    args = ["publish", "--folder", f, name, "--id", "x", "--place", "徳島県", "--word", "w", "--local"]
    assert cli.main(args) == 1
    err = capsys.readouterr().err
    assert "観察ではありません" in err and "Traceback" not in err


def test_concept_mark_reason_and_instead_are_one_line(seedfolder):
    f = str(seedfolder)
    assert cli.main(["init", "--folder", f]) == 0
    args = ["concept", "--folder", f, "mark", "leaf", "wrong"]
    args += ["--reason", EVIL, "--instead", "x\n- concept: y"]
    assert cli.main(args) == 0
    text = Folder(seedfolder).concepts.read_text(encoding="utf-8")
    assert "\n## Record" not in text and "\n- concept: y" not in text
    nouns = concepts.FieldConcepts.load(Folder(seedfolder)).nouns()
    assert "x - concept: y" in nouns and "y" not in nouns


# ---------------------------------------------------------------- 検-054: 読めない一覧を上書きしない（R1 の FieldsUnreadable を受ける）

BROKEN_LIST = 'current = "a"\n[[field]\nname = "real1"\n'


def test_project_add_and_use_on_an_unreadable_list(tmp_path, fields_in_tmp, capsys):
    fields_in_tmp.parent.mkdir(parents=True, exist_ok=True)
    fields_in_tmp.write_text(BROKEN_LIST, encoding="utf-8")
    for argv in (
        ["project", "add", "other", str(tmp_path / "c")],
        ["field", "add", "other", str(tmp_path / "c")],
    ):
        assert cli.main(argv) == 1
        err = capsys.readouterr().err
        assert "上書きしていません" in err and str(fields_in_tmp) in err and "Traceback" not in err
    assert fields_in_tmp.read_text(encoding="utf-8") == BROKEN_LIST


def test_app_switch_on_an_unreadable_list_says_so(seedfolder, fields_in_tmp, tmp_path):
    from test_app import FakePage, run, texts

    from seed.app.main import App

    seedfolder.mkdir(parents=True)
    app = App(FakePage(), str(seedfolder))
    fields_in_tmp.parent.mkdir(parents=True, exist_ok=True)
    fields_in_tmp.write_text(BROKEN_LIST, encoding="utf-8")
    run(app.open_other_folder(str(tmp_path / "other")))  # 開いたフォルダーを一覧に覚える所
    assert fields_in_tmp.read_text(encoding="utf-8") == BROKEN_LIST
    said = [t for d in app.page.dialogs for t in texts(d)]
    assert said == [app.t("fields_unreadable", path=fields_mod.fields_path())]
    assert app.project == seedfolder  # 開き直さない


# ---------------------------------------------------------------- 検-056: seed が書いた理由は出し、ファイルの値は出さない


def test_errors_keep_seed_reasons_without_file_values(obs, capsys):
    f = str(obs.parent.parent)
    text = obs.read_text(encoding="utf-8")
    obs.write_text(text.replace("time: '14:21:07'", "time: 'ひみつの値'"), encoding="utf-8")
    assert cli.main(["say", "--folder", f, obs.stem, "note", "x"]) == 1
    err = capsys.readouterr().err
    assert "time は HH:MM:SS" in err and "ひみつの値" not in err
    obs.write_text("---\n" + "k: " + "x" * 40000 + "\n---\n", encoding="utf-8")
    assert cli.main(["mark", "--folder", f, obs.stem, "overall", "right"]) == 1
    err = capsys.readouterr().err
    assert "前書きは 32768 bytes まで" in err and "xxxx" not in err
