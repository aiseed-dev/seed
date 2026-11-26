# SPDX-License-Identifier: AGPL-3.0-or-later
"""検-052: 行の終わりの [数] と、観察の一覧を回る所。"""

import logging

import pytest

from seed import cli
from seed.records import Folder, Line, Observation

OBS = """---
date: '2026-11-05'
time: '14:21:07'
photos: []
language: ja
---
## Reading (claude-opus-5-5)
- overall: 草が大半 [0.80]  → farmer: right

## Data
(none)

## Record
{record}
"""


def test_number_outside_0_1_stays_in_text():
    l = Line.parse("- overall: 株の数 [5]")
    assert (l.text, l.confidence) == ("株の数 [5]", None)
    l = Line.parse("- overall: 株の数 [5] [0.80]")
    assert (l.text, l.confidence) == ("株の数 [5]", 0.8)
    assert Line.parse("- overall: 草 [1.5]").text == "草 [1.5]"
    assert Line.parse("- overall: 草 [0.70]").confidence == 0.7  # AI の行は今まで通り


def test_observation_with_big_number_reads():
    obs = Observation.parse(OBS.format(record="- note: 株の数 [5]"))
    assert obs.record[0].text == "株の数 [5]"


@pytest.mark.parametrize(
    "text",
    [
        "株の数 [5]",
        "自分の言葉 [0.90]",
        "自分の言葉 [1]",
        "見た  → farmer: right",
        "見た → farmer: wrong (いや)",
    ],
)
@pytest.mark.parametrize("key", ["did", "saw", "said", "note", "ask", "decided"])
def test_person_line_round_trip(key, text):
    l = Line(key, text)
    back = Line.parse(l.render())
    assert (back.key, back.text, back.confidence, back.verdict) == (key, text, None, None)


def _observed(seedfolder, photo) -> str:
    f = str(seedfolder)
    assert cli.main(["observe", "--folder", f, "--claude-code", str(photo)]) == 0
    return f


@pytest.mark.parametrize("text", ["株の数 [5]", "自分の言葉 [0.90]"])
def test_seed_say_round_trip(seedfolder, photo, text):
    f = _observed(seedfolder, photo)
    assert cli.main(["--folder", f, "say", "2026-11-05-142107", "note", text]) == 0
    obs = Observation.read(seedfolder / "observations" / "2026-11-05-142107.md")
    got = obs.record[-1]
    assert (got.key, got.text, got.confidence, got.verdict) == ("note", text, None, None)
    # もう一度書けて、一覧の命令も落ちない
    assert cli.main(["--folder", f, "say", "2026-11-05-142107", "saw", "次"]) == 0
    assert cli.main(["--folder", f, "marks"]) == 0


def _folder(tmp_path) -> Folder:
    f = Folder(tmp_path / "f")
    f.init()
    good = OBS.format(record="(none)")
    (f.observations / "2026-11-05-142107.md").write_text(good, encoding="utf-8")
    return f


@pytest.mark.parametrize(
    "bad",
    [
        "前書きの無いファイル\n",
        "---\ndate: '2026-11-04'\ntime: '10:00:00'\nlocation: [\n---\n",  # YAML の誤り
        "---\n- a\n---\n",  # 鍵と値の組でない（TypeError）
        b"\xff\xfe\x00bad",  # UTF-8 でない
        "---\ndate: '2026-11-04'\ntime: '09:00:00'\nphotos: [/etc/passwd]\n---\n",  # ValueError
    ],
)
def test_marks_skip_unreadable(tmp_path, caplog, bad):
    f = _folder(tmp_path)
    p = f.observations / "2026-11-04-100000.md"
    if isinstance(bad, bytes):
        p.write_bytes(bad)
    else:
        p.write_text(bad, encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="seed.records"):
        marks = f.marks()
    assert [m.text for m in marks] == ["草が大半"]
    assert "2026-11-04-100000.md" in caplog.text
    assert "/etc/passwd" not in caplog.text and "前書きの無い" not in caplog.text
    later = Observation(date="2026-11-06", time="10:00:00")
    assert f.previous_observation(later).time == "14:21:07"


def test_readme_in_observations(tmp_path):
    f = _folder(tmp_path)
    (f.observations / "README.md").write_text("# 観察\n", encoding="utf-8")
    assert len(f.marks()) == 1
    assert f.previous_observation(Observation(date="2026-11-06", time="10:00:00")) is not None


def test_previous_observation_with_bad_location(tmp_path):
    f = _folder(tmp_path)
    (f.observations / "2026-11-04-100000.md").write_text(
        "---\ndate: '2026-11-04'\ntime: '10:00:00'\nlocation: {points: 1}\n---\n", encoding="utf-8"
    )
    later = Observation(date="2026-11-06", time="10:00:00", location={"center": [34.0, 134.0]})
    assert f.previous_observation(later).time == "14:21:07"


def test_unquoted_time():
    text = OBS.format(record="(none)").replace("time: '14:21:07'", "time: 10:00:00")
    obs = Observation.parse(text)
    assert obs.time == "10:00:00"
    assert obs.filename == "2026-11-05-100000.md"
    assert Observation.parse(obs.render()).time == "10:00:00"


@pytest.mark.parametrize(
    "raw,want", [("10:00:00", "10:00:00"), ("1:02:03", "01:02:03"), ("23:59:59", "23:59:59")]
)
def test_unquoted_time_hms(raw, want):
    text = OBS.format(record="(none)").replace("time: '14:21:07'", f"time: {raw}")
    assert Observation.parse(text).time == want


@pytest.mark.parametrize("raw", ["10:00", "99:00:00"])
def test_unquoted_time_not_hms_is_refused(raw):
    # 10:00 は YAML が 600 にする。HH:MM:SS の 1〜23 時からは 3600 以上しか来ないので、違う時刻として読まない
    text = OBS.format(record="(none)").replace("time: '14:21:07'", f"time: {raw}")
    with pytest.raises(ValueError, match="HH:MM:SS"):
        Observation.parse(text)
