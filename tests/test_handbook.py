# SPDX-License-Identifier: AGPL-3.0-or-later
"""手引きが決める物（設計書 §5.21。seed.handbook）。見本の手引きは tmp に作る（handbooks/ の中身に依らない）。"""

import datetime as dt
import hashlib
import json
from pathlib import Path

import pytest

from seed import cli, direct, local
from seed import handbook as HB
from seed import prompts as P
from seed.app import strings as S
from seed.records import READING_KEYS, Folder, Line, Observation, Plan, sort_reading

REPO = Path(__file__).resolve().parents[1]

GARDEN = """\
---
name: garden
description: 庭と鉢の植物を、同じ株を近くで見る手引き。
seed:
  place: 庭
  place_en: garden
  read: 01-読む.md
  plan:
  science: []
  reading:
    leaf: 葉の色と形。斑点、虫の跡
    overall: 全体。何が見えるか（庭）
    flower: 花。咲いているか、蕾か
    uncertain: 分からないこと（庭）
---

# 庭の手引き
"""
GARDEN_KEYS = (
    "leaf", "overall", "flower",  # 手引きの順
    "plants", "dominant", "tags", "zone", "change",  # 足した芯の key（芯の順）
    "basis", "uncertain", "next_to_observe",  # いつも最後
)  # fmt: skip


@pytest.fixture(autouse=True)
def place_back():
    """文の呼び名と key の名を、テストの後に自然農法の物へ戻す。"""
    yield
    S.set_handbook(None)


@pytest.fixture
def pkg(tmp_path, monkeypatch):
    """パッケージの手引き（自然農法）の代わり。前書きに seed: は無い。"""
    p = tmp_path / "pkg-skill"
    p.mkdir()
    (p / "SKILL.md").write_text(
        "---\nname: seed\ndescription: 自然農法の畑の手引き。\n---\n# 共通\n", encoding="utf-8"
    )
    for name in ("06-畑を読む.md", "09-栽培計画.md", "02-地質と土.md", "04-生物.md"):
        (p / name).write_text(f"# 共通の {name}\n", encoding="utf-8")
    monkeypatch.setattr(cli, "package_skill", lambda: p)
    return p


def folder_with(
    tmp_path, skill: str, chapters=("06-畑を読む.md", "09-栽培計画.md", "02-地質と土.md", "04-生物.md")
):
    f = Folder(tmp_path / "seed")
    f.init()
    f.skill.mkdir(parents=True, exist_ok=True)
    (f.skill / "SKILL.md").write_text(skill, encoding="utf-8")
    for name in chapters:
        (f.skill / name).write_text(f"# 本人の {name}\n", encoding="utf-8")
    return f


def obs_for() -> Observation:
    o = Observation(date="2026-11-05", time="14:21:07", language="ja")
    o.photos = ["photos/2026-11-05/142107.jpg"]
    o.record = [Line("said", "土は固い")]
    return o


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def fake_run(monkeypatch, lines: list[dict]) -> list[list[str]]:
    """手元の claude の代わり。渡された引数を残し、lines を返す。"""
    seen: list[list[str]] = []
    monkeypatch.setattr(local, "available", lambda: "/usr/bin/claude")

    def run(cmd, cwd, timeout, env=None):
        seen.append(cmd)
        return {"structured_output": {"lines": lines}, "modelUsage": {"claude-opus-5-5": {}}}

    monkeypatch.setattr(local, "_run", run)
    return seen


def schema_keys(cmd: list[str]) -> list[str]:
    schema = json.loads(cmd[cmd.index("--json-schema") + 1])
    return schema["properties"]["lines"]["items"]["properties"]["key"]["enum"]


# ---------------------------------------------------------------- (a) seed: の無い手引きは、直す前と一字も変わらない

# 直す前（2026-11-11、§5.21 の前）のコードで、下の folder_with(tmp_path, "# 手引き\n" …) から作った文の sha256。
# 道は "<root>" に置き換えた。読みの依頼の決まり（highlights.prompt_rules など）を直したら、ここも作り直す
BEFORE = {
    "system_read": "57dedd28dbdad412bf18b5cc5ac757cea0016b1e7da360e9dee48a204840d66c",
    "system_plan": "cd8d3f49089fb1e03fca965d895121ab07f7eb92a29c57d17819621ba1bb0015",
    "prompt": "e886dcf5e47b1c7e18992597a4b8f756d08ea234b6c71f6290c61df5cbc1e612",
    "local_schema": "39ed2e7638ef5f00fca82aa86b4ab4c9d2595a2599a18444d3e5200897bb0700",
    "task": "b2fce19745879eb3a0ccdc24c673a3715dd86eb6d9a047400fd8c7ba01cbe504",
    "schema": "7b72e5eac9e1bfdd3c9d7acf6ac2bd38d75689f6dbb7069afdd0795afce70f44",
    "user": "2110bd1b35792d20a47bf4245e5a3623594528c6a39784ef35841a47c7c8a396",
}


def test_without_seed_block_nothing_changes(tmp_path, pkg):
    f = folder_with(tmp_path, "# 手引き\n", chapters=())
    for name in ("06-畑を読む.md", "09-栽培計画.md", "02-地質と土.md", "04-生物.md"):
        (f.skill / name).write_text(f"# {name[:2]}\n", encoding="utf-8")
    root = str(f.root)
    hb = HB.load(f)
    assert hb == HB.DEFAULT and hb.default and not hb.problem
    assert hb.keys == READING_KEYS and hb.words == P.KEY_WORDS
    assert sha(local.system_prompt(f)) == BEFORE["system_read"]
    assert sha(local.system_prompt(f, hb.plan)) == BEFORE["system_plan"]
    assert sha(local.prompt(f, obs_for(), None).replace(root, "<root>")) == BEFORE["prompt"]
    assert sha(json.dumps(local.schema_for(hb.keys), ensure_ascii=False)) == BEFORE["local_schema"]
    assert sha(P.TASK) == BEFORE["task"] and P.task_for(hb.reading) == P.TASK
    assert sha(json.dumps(P.SCHEMA, ensure_ascii=False)) == BEFORE["schema"]
    assert P.schema_for(hb.keys) == P.SCHEMA
    assert sha(P.user_content([], [], [], "x", language="ja")[-1]["text"]) == BEFORE["user"]
    # 本人の鍵の道（handbook を渡す）とサーバーの道（渡さない）で同じ要求
    args = ("claude-opus-5-5", f.skill, [], [], [], None, "- said: x", "ja")
    assert P.read_request(*args, handbook=hb) == P.read_request(*args)
    assert direct.tools_for(hb.keys) is P.TOOLS


def test_front_matter_without_seed_block_is_the_default(tmp_path, pkg):
    f = folder_with(tmp_path, "---\nname: seed\ndescription: 畑の手引き\n---\n# 手引き\n")
    assert HB.load(f) == HB.DEFAULT
    S.set_handbook(HB.load(f))
    assert S.key_label("overall", "ja") == S.STRINGS["ja"]["key_overall"]


def test_app_strings_keep_the_field_word():
    """{place} にした文は、手引きが自然農法の時、直す前の文のまま。"""
    S.set_handbook(HB.DEFAULT)
    assert S.s("talk_hello", "ja") == (
        "こんにちは。畑の写真を送ると、何が写っているかを読んで、一つ問い返し、次に撮るとよい物を言います。"
    )
    assert S.s("talk_hint", "ja") == "畑の事を書く・頼む"
    assert S.s("set_kind", "ja") == "今見ている畑"
    assert S.s("own", "ja") == "自分の畑"
    assert S.s("candidate", "ja") == "自分の畑でない（候補地）"
    assert S.s("card_plants", "ja") == "この畑で見つけた草"
    assert S.s("set_kind", "en") == "Field you are looking at"
    assert S.s("talk_hint", "en") == "Write about the field"
    assert S.s("own", "en") == "My own field"
    assert S.s("weather_no_coord", "en").startswith("No field coordinates.")
    # 呼び名を渡した時はそれ（ほかの鍵と一緒でも）
    assert S.s("talk_hint", "ja", place="庭") == "庭の事を書く・頼む"
    # 章の名、命令の名、畑のフォルダーの文は変えない
    assert S.s("field_set", "ja", name="北", project="p") == "今の畑を「北」にした（p）"


# ---------------------------------------------------------------- (b) 見本の手引きで、章、key、名、呼び名が替わる


def test_handbook_reads_seed_block(tmp_path, pkg):
    f = folder_with(tmp_path, GARDEN, chapters=("01-読む.md",))
    hb = HB.load(f)
    assert not hb.problem and not hb.default
    assert (hb.place, hb.place_en, hb.read, hb.plan, hb.science) == ("庭", "garden", "01-読む.md", "", ())
    assert hb.keys == GARDEN_KEYS
    assert hb.words["leaf"] == "葉の色と形。斑点、虫の跡"
    assert hb.words["uncertain"] == "分からないこと（庭）"  # 手引きが書いた芯の key の一言はそのまま
    assert hb.words["plants"] == P.KEY_WORDS["plants"]  # 足した芯の key は今の一言
    assert hb.label("leaf") == "葉の色と形" and hb.label("flower") == "花"
    assert "soil_surface" not in hb.keys and "crops" not in hb.keys


def test_chapters_keys_and_schema_follow_the_handbook(tmp_path, pkg, monkeypatch):
    f = folder_with(tmp_path, GARDEN, chapters=("01-読む.md",))
    system = local.system_prompt(f)
    assert "本人の 01-読む.md" in system
    assert "共通の 06-畑を読む.md" not in system and "02-地質と土" not in system and "04-生物" not in system
    assert "key は手引きの順（leaf … next_to_observe）" in local.prompt(f, obs_for(), None)

    seen = fake_run(
        monkeypatch,
        [
            {"key": "next_to_observe", "text": "蕾を近くで", "confidence": 0.6},
            {"key": "leaf", "text": "下の葉に黄色い斑点", "confidence": 0.7},
            {"key": "soil_surface", "text": "知らない key", "confidence": 0.5},
        ],
    )
    reading = local.read(f, obs_for())
    assert schema_keys(seen[0]) == list(GARDEN_KEYS)
    assert [l.key for l in reading.lines][:2] == ["leaf", "next_to_observe"]

    hb = HB.load(f)
    task = P.task_for(hb.reading)
    assert "- leaf: 葉の色と形。斑点、虫の跡" in task and "soil_surface" not in task
    req = P.read_request("claude-opus-5-5", f.skill, [], handbook=hb, language="ja")
    assert req["messages"][0]["content"][-1]["text"].endswith("この庭の読みを lines に。")
    enum = req["output_config"]["format"]["schema"]["properties"]["lines"]["items"]["properties"]["key"][
        "enum"
    ]
    assert enum == list(GARDEN_KEYS)
    assert (
        P.to_lines({"lines": [{"key": "leaf", "text": "斑点", "confidence": 0.5}]}, "ja", hb.keys)[0].key
        == "leaf"
    )
    assert "leaf" in next(t for t in direct.tools_for(hb.keys) if t["name"] == "write_reading")["description"]
    assert "手引き 01 の通りに" in local.talk_rules(f, None, "ja")


def test_labels_and_place_word_follow_the_handbook(tmp_path, pkg):
    f = folder_with(tmp_path, GARDEN, chapters=("01-読む.md",))
    S.set_handbook(HB.load(f))
    assert S.key_label("leaf", "ja") == "葉の色と形"
    assert S.key_label("overall", "ja") == "全体"  # 手引きが書いた key は手引きの名
    assert S.s("talk_hint", "ja") == "庭の事を書く・頼む"
    assert S.s("set_kind", "ja") == "今見ている庭"
    assert S.s("set_kind", "en") == "Garden you are looking at"
    assert S.s("talk_hello", "en").startswith("Hello. Send a photo of your garden:")
    S.set_handbook(None)
    assert S.key_label("leaf", "ja") == "leaf" and S.s("talk_hint", "ja") == "畑の事を書く・頼む"


def test_written_one_liner_wins_over_seed_label_in_japanese(tmp_path, pkg):
    skill = GARDEN.replace(
        "    leaf: 葉の色と形。斑点、虫の跡\n",
        "    leaf: 葉の色と形。斑点、虫の跡\n    plants: 株。何の植物か\n",
    )
    S.set_handbook(HB.load(folder_with(tmp_path, skill, chapters=("01-読む.md",))))
    assert S.STRINGS["ja"]["key_plants"] != "株"
    assert S.key_label("plants", "ja") == "株"
    assert S.key_label("leaf", "ja") == "葉の色と形"
    assert S.key_label("tags", "ja") == S.STRINGS["ja"]["key_tags"]  # 芯を既定の言い方で足した分は seed の名
    assert S.key_label("plants", "en") == S.STRINGS["en"]["key_plants"]  # 英語は seed の名


def test_default_handbook_keeps_every_builtin_label(tmp_path, pkg):
    builtin = [f"key_{k}" for k in READING_KEYS]
    assert len(builtin) == 19
    want = {(k, lang): S.key_label(k[4:], lang) for k in builtin for lang in ("ja", "en")}
    S.set_handbook(HB.load(folder_with(tmp_path, "---\nname: x\ndescription: y\n---\n# x\n")))
    S.set_handbook(HB.DEFAULT)
    assert {(k, lang): S.key_label(k[4:], lang) for k in builtin for lang in ("ja", "en")} == want
    for k in builtin:
        assert want[(k, "ja")] == S.STRINGS["ja"][k] and want[(k, "en")] == S.STRINGS["en"][k]


def test_no_plan_chapter_answers_without_claude(tmp_path, pkg, monkeypatch):
    f = folder_with(tmp_path, GARDEN, chapters=("01-読む.md",))
    monkeypatch.setattr(local, "available", lambda: "/usr/bin/claude")
    monkeypatch.setattr(local, "_run", lambda *a, **k: pytest.fail("Claude を呼んだ"))
    with pytest.raises(local.LocalError) as e:
        local.plan(f, Plan.new("ja"))
    assert S.error_text(e.value, "ja") == "この手引きに計画の章はありません。"

    from seed.settings import Settings

    desk = direct.Desk(f, Settings(folder=str(f.root)))
    assert direct.t_write_plan(desk, {"lines": []}) == direct.NO_PLAN
    assert not f.plan.exists()


def test_plan_command_says_there_is_no_plan_chapter(seedfolder, pkg, monkeypatch, capsys):
    assert cli.main(["init", "--folder", str(seedfolder)]) == 0
    (seedfolder / "skill" / "SKILL.md").write_text(GARDEN, encoding="utf-8")
    monkeypatch.setattr(local, "available", lambda: "/usr/bin/claude")
    monkeypatch.setattr(local, "_run", lambda *a, **k: pytest.fail("Claude を呼んだ"))
    capsys.readouterr()
    assert cli.main(["plan", "--folder", str(seedfolder)]) == 0
    out = capsys.readouterr().out
    assert "この手引きに計画の章はありません。" in out and "Claude" not in out


# ---------------------------------------------------------------- (c) 見本の手引きで書いた観察を、今の手引きに戻して読める


def test_observation_written_with_other_keys_reads_back(tmp_path, pkg, monkeypatch):
    f = folder_with(tmp_path, GARDEN, chapters=("01-読む.md",))
    fake_run(
        monkeypatch,
        [
            {"key": "leaf", "text": "下の葉に黄色い斑点", "confidence": 0.7},
            {"key": "flower", "text": "蕾が三つ", "confidence": 0.6},
            {"key": "overall", "text": "鉢のミニトマト", "confidence": 0.8},
        ],
    )
    obs = obs_for()
    reading = local.read(f, obs)
    obs.reading = reading.lines
    obs.model = reading.model
    path = f.observation_path(obs)
    obs.write(path)

    (f.skill / "SKILL.md").write_text("# 手引き\n", encoding="utf-8")  # 今の手引きに戻す
    assert HB.load(f) == HB.DEFAULT
    back = Observation.read(path)
    assert [(l.key, l.text) for l in back.reading] == [
        ("leaf", "下の葉に黄色い斑点"),
        ("overall", "鉢のミニトマト"),
        ("flower", "蕾が三つ"),
    ]
    # 今の key の順では、知らない key（leaf、flower）は後ろに並ぶ
    assert [l.key for l in sort_reading(back.reading)] == ["overall", "leaf", "flower"]
    S.set_handbook(HB.load(f))
    assert S.key_label("leaf", "ja") == "leaf"


# ---------------------------------------------------------------- (d) 壊れた前書きは今の値で、何が読めなかったかを一行


@pytest.mark.parametrize(
    "front",
    [
        "seed: [\n",  # YAML が壊れている
        "seed: 庭\n",  # 欄が組でない
        "seed:\n  reading:\n    Leaf: 葉\n",  # key の形
        "seed:\n  reading:\n    leaf: 3\n",  # 一言が文字でない
        "seed:\n  read: ../06-畑を読む.md\n",  # 章の名に道
        "seed:\n  science: 02-地質と土.md\n",  # 並びでない
    ],
)
def test_broken_front_matter_falls_back(tmp_path, pkg, front):
    f = folder_with(tmp_path, f"---\nname: x\n{front}---\n# 手引き\n")
    hb = HB.load(f)
    assert hb.problem and "\n" not in hb.problem and str(f.skill / "SKILL.md") in hb.problem
    assert hb.default and hb.keys == READING_KEYS and hb.read == local.CHAPTER_READ
    assert "本人の 06-畑を読む.md" in local.system_prompt(f)
    line = S.s("handbook_problem", "ja", why=hb.problem)
    assert line.startswith("手引きの前書き（seed:）を読めなかったので") and "\n" not in line


# ---------------------------------------------------------------- (e) seed handbook list / use


@pytest.fixture
def books(tmp_path, monkeypatch):
    base = tmp_path / "handbooks"
    (base / "garden").mkdir(parents=True)
    (base / "garden" / "SKILL.md").write_text(GARDEN, encoding="utf-8")
    (base / "garden" / "01-読む.md").write_text("# 01 読む\n", encoding="utf-8")
    (base / "garden" / "sources.md").write_text("# 資料\n", encoding="utf-8")
    monkeypatch.setattr(HB, "package_handbooks", lambda: base)
    return base


def test_handbook_list(seedfolder, pkg, books, capsys):
    assert cli.main(["handbook", "list", "--folder", str(seedfolder)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == ["farm\t自然農法の畑の手引き。", "garden\t庭と鉢の植物を、同じ株を近くで見る手引き。"]


ASIDE = f"skill-{dt.date.today().isoformat()}-前"


def test_handbook_use_moves_the_old_one_aside(seedfolder, pkg, books, capsys):
    """場所の無いプロジェクト: 根の skill/ を notes/skill-<日>-前/ に残して、選んだ手引きを写す。"""
    f = str(seedfolder)
    assert cli.main(["init", "--folder", f]) == 0
    capsys.readouterr()
    farm = (seedfolder / "skill" / "SKILL.md").read_text(encoding="utf-8")
    assert cli.main(["handbook", "use", "garden", "--folder", f]) == 0
    out = capsys.readouterr().out
    assert "写した" in out and ASIDE in out and "notes に移して" in out
    assert (seedfolder / "notes" / ASIDE / "SKILL.md").read_text(encoding="utf-8") == farm
    assert sorted(p.name for p in (seedfolder / "skill").iterdir()) == [
        "01-読む.md",
        "SKILL.md",
        "sources.md",
    ]
    assert HB.load(Folder(seedfolder)).place == "庭"

    # もう一度: 同じ手引きなので何もしない
    assert cli.main(["handbook", "use", "garden", "--folder", f]) == 0
    assert "もう手引き「garden」" in capsys.readouterr().out
    assert sorted(p.name for p in seedfolder.iterdir() if p.name.startswith("skill")) == ["skill"]
    assert [p.name for p in (seedfolder / "notes").iterdir() if p.name.startswith("skill")] == [ASIDE]

    # 前の名が埋まっていれば -2
    assert cli.main(["handbook", "use", "farm", "--folder", f]) == 0
    assert f"{ASIDE}-2" in capsys.readouterr().out
    assert HB.front_name(seedfolder / "notes" / f"{ASIDE}-2") == "garden"
    assert (seedfolder / "skill" / "SKILL.md").read_text(encoding="utf-8") == farm
    assert (seedfolder / "notes" / ASIDE / "SKILL.md").read_text(encoding="utf-8") == farm

    assert cli.main(["handbook", "use", "moon", "--folder", f]) == 1
    assert "moon" in capsys.readouterr().err


def test_handbook_use_aside_photos_are_not_loose(seedfolder, pkg, books):
    """前の手引きの写真は notes/ に移り、畑に入っていない写真の走査に出ない。"""
    from seed import loose

    f = str(seedfolder)
    assert cli.main(["init", "--folder", f]) == 0
    photo = seedfolder / "skill" / "plants" / "x" / "photos" / "a.jpg"
    photo.parent.mkdir(parents=True)
    photo.write_bytes(b"\xff\xd8\xff\xd9")
    assert cli.main(["handbook", "use", "garden", "--folder", f]) == 0
    assert (seedfolder / "notes" / ASIDE / "plants" / "x" / "photos" / "a.jpg").is_file()
    assert loose.candidates(seedfolder) == []
    assert all(i.path.name != "a.jpg" for g in loose.scan(seedfolder) for i in g.items)


def test_handbook_use_needs_a_place(seedfolder, pkg, books, capsys):
    """場所の在るプロジェクト: 場所を名指ししなければ、無い場所なら、何も写さない。"""
    f = str(seedfolder)
    assert cli.main(["init", "--folder", f]) == 0
    for name in ("鉢", "裏"):
        assert cli.main(["field", "new", name, "--folder", f]) == 0
    capsys.readouterr()
    root_skill = (seedfolder / "skill" / "SKILL.md").read_text(encoding="utf-8")

    def skills():
        return sorted(str(p.relative_to(seedfolder)) for p in seedfolder.rglob("skill*") if p.is_dir())

    before = skills()
    assert cli.main(["handbook", "use", "garden", "--folder", f]) == 1
    err = capsys.readouterr().err
    assert "--field" in err and "裏, 鉢" in err and "\n" not in err.strip()
    assert cli.main(["handbook", "use", "garden", "--field", "庭", "--folder", f]) == 1
    err = capsys.readouterr().err
    assert "場所「庭」は無い" in err and "seed field new 庭" in err
    assert skills() == before

    # 在る場所（自分の skill/ は無い）: その場所に写し、根は触らない
    assert cli.main(["handbook", "use", "garden", "--field", "鉢", "--folder", f]) == 0
    assert "写した" in capsys.readouterr().out
    dest = seedfolder / "fields" / "鉢" / "skill"
    assert sorted(p.name for p in dest.iterdir()) == ["01-読む.md", "SKILL.md", "sources.md"]
    assert HB.load(Folder(seedfolder / "fields" / "鉢", project=seedfolder)).place == "庭"
    assert (seedfolder / "skill" / "SKILL.md").read_text(encoding="utf-8") == root_skill
    assert not list(seedfolder.glob("skill-*")) and not list((seedfolder / "fields" / "鉢").glob("skill-*"))

    # 場所のフォルダーを指す --folder でも同じ
    assert cli.main(["handbook", "use", "garden", "--folder", str(seedfolder / "fields" / "裏")]) == 0
    assert (seedfolder / "fields" / "裏" / "skill" / "SKILL.md").is_file()


def test_handbook_use_does_not_take_a_project_name_for_a_place(
    seedfolder, pkg, books, capsys, tmp_path, monkeypatch
):
    """--field に一覧のプロジェクトの名を渡しても、ほかのプロジェクトへ写さない。"""
    from seed import fields as fields_mod

    other = tmp_path / "other"
    f = str(seedfolder)
    assert cli.main(["init", "--folder", f]) == 0
    assert cli.main(["field", "new", "鉢", "--folder", f]) == 0
    monkeypatch.setattr(fields_mod, "chosen", lambda *a, **k: str(other) if a and a[0] == "other" else None)
    capsys.readouterr()
    assert cli.main(["handbook", "use", "garden", "--field", "other", "--folder", f]) == 1
    assert "seed field new other" in capsys.readouterr().err
    assert not other.exists()


def test_talk_rules_name_the_handbook_command(tmp_path, pkg):
    f = folder_with(tmp_path, "# 手引き\n")
    rules = local.talk_rules(f, None, "ja")
    assert "ここは庭として見たい" in rules and f"seed handbook use <名> --folder {f.root}" in rules
    assert "handbook" in local.TALK_COMMANDS


# ---------------------------------------------------------------- (f) handbooks/ の手引きはどれも読める


@pytest.mark.parametrize(
    "book",
    sorted(p for p in (REPO / "handbooks").iterdir() if p.is_dir()) if (REPO / "handbooks").is_dir() else [],
    ids=lambda p: p.name,
)
def test_packaged_handbooks_parse(book):
    hb = HB.parse((book / "SKILL.md").read_text(encoding="utf-8"), str(book / "SKILL.md"))
    assert not hb.problem, hb.problem
    assert (book / hb.read).is_file()
