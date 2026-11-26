"""検-025: 機械の写しは、ファイルの名の全体（`<名>-<日付 8 桁>-<時刻 6 桁>.txt`）で選ぶ。"""

import datetime as dt

from kagi import machine


def _save(d, host, day):
    return machine.save_facts(d, host, "# kagi-facts 1\n", dt.datetime(2026, 11, day, 9, 0, 0))


def test_web_does_not_pick_web_2(tmp_path):
    a1 = _save(tmp_path, "web", 1)
    a2 = _save(tmp_path, "web", 2)
    _save(tmp_path, "web-2", 3)
    _save(tmp_path, "web-2", 4)
    assert a1.name == "web-20261101-090000.txt"
    assert machine.latest_facts(tmp_path, "web") == a2
    assert machine.previous_facts(tmp_path, "web") == a1
    assert machine.latest_facts(tmp_path, "web-2").name == "web-2-20261104-090000.txt"
    # web の写しが一つだけなら、前の写しは無い（web-2 の写しと比べない）
    a1.unlink()
    assert machine.previous_facts(tmp_path, "web") is None


def test_no_web_snapshot_finds_nothing(tmp_path):
    _save(tmp_path, "web-2", 3)
    _save(tmp_path, "web-2", 4)
    assert machine.latest_facts(tmp_path, "web") is None
    assert machine.previous_facts(tmp_path, "web") is None


def test_other_shapes_are_not_snapshots(tmp_path):
    d = tmp_path / machine.FACTS_DIR
    d.mkdir()
    for name in (
        "web-x.txt",
        "web-2026-1101.txt",
        "web-20261101-0900.txt",
        "web-２０２６１１０１-090000.txt",
    ):
        (d / name).write_text("# kagi-facts 1\n", "utf-8")
    assert machine.latest_facts(tmp_path, "web") is None
