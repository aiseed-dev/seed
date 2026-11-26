# SPDX-License-Identifier: AGPL-3.0-or-later
"""検-053: place.md に行を足しても、本人が足した文と見出しは元の位置と字のまま残る。"""

from seed.records import Folder, Line

PLACE = """前のメモ: 借りる話は春に。

## Data
- geology: 砂岩（出典: 産総研）
注: この節は照会の結果。
(none)

## 本人の見出し
自分で書いた文。
- 行の形でも本人の物

## Record
- saw: 一つ目の Record の行

## Record
- did: 二つ目の Record の行
後ろの注
"""


def _folder(tmp_path) -> Folder:
    f = Folder(tmp_path / "f")
    f.root.mkdir()
    f.place.write_text(PLACE, encoding="utf-8")
    return f


def _check_kept(text: str) -> None:
    assert text.startswith("前のメモ: 借りる話は春に。\n\n## Data\n")
    assert "注: この節は照会の結果。" in text
    assert "## 本人の見出し\n自分で書いた文。\n- 行の形でも本人の物\n\n" in text
    assert "- saw: 一つ目の Record の行" in text and "- did: 二つ目の Record の行" in text
    assert "後ろの注" in text
    assert text.count("## Record") == 1 and text.count("## Data") == 1
    # 並びも元のまま: Data → 本人の見出し → Record
    assert text.index("## Data") < text.index("## 本人の見出し") < text.index("## Record")


def test_add_place_data_keeps_everything(tmp_path):
    f = _folder(tmp_path)
    assert f.add_place_data([Line("soil", "褐色森林土（出典: 農研機構）")]) == 1
    text = f.place.read_text(encoding="utf-8")
    _check_kept(text)
    assert [l.key for l in f.place_data()] == ["geology", "soil"]
    assert [l.text for l in f.place_record()] == ["一つ目の Record の行", "二つ目の Record の行"]


def test_add_place_record_keeps_everything(tmp_path):
    f = _folder(tmp_path)
    assert f.add_place_record([Line("note", "井戸は北の角（本人）")]) == 1
    text = f.place.read_text(encoding="utf-8")
    _check_kept(text)
    assert [l.text for l in f.place_record()] == [
        "一つ目の Record の行",
        "二つ目の Record の行",
        "井戸は北の角（本人）",
    ]
    # もう一度足しても、何も消えない
    assert f.add_place_data([Line("soil", "x（出典: y）")]) == 1
    _check_kept(f.place.read_text(encoding="utf-8"))


def test_place_written_by_init_stays_the_same(tmp_path):
    f = Folder(tmp_path / "g")
    f.init()
    f.add_place_data([Line("geology", "砂岩")])
    f.add_place_record([Line("saw", "芽")])
    assert f.place.read_text(encoding="utf-8") == "## Data\n- geology: 砂岩\n\n## Record\n- saw: 芽\n"


def test_missing_sections_are_added(tmp_path):
    f = Folder(tmp_path / "h")
    f.root.mkdir()
    f.place.write_text("メモだけ\n", encoding="utf-8")
    f.add_place_record([Line("saw", "芽")])
    f.add_place_data([Line("geology", "砂岩")])
    text = f.place.read_text(encoding="utf-8")
    assert text.startswith("メモだけ\n")
    assert [l.text for l in f.place_record()] == ["芽"] and [l.text for l in f.place_data()] == ["砂岩"]


# ---------------------------------------------------------------- 照会で届かなかった元の行（lookup.not_reached）


def _nr(day: str, language: str = "ja") -> Line:
    from seed import lookup

    return lookup.not_reached("hazard", "重ねるハザードマップ", day, language)


def _reached() -> Line:
    return Line("hazard", "浸水想定区域の外（出典: 重ねるハザードマップ、確認日 2026-11-26）")


def _hazard(f: Folder) -> list[str]:
    return [l.text for l in f.place_data() if l.key == "hazard"]


def test_not_reached_then_reached(tmp_path):
    f = _folder(tmp_path)
    assert f.add_place_data([_nr("2026-11-25")]) == 1
    assert f.add_place_data([_reached()]) == 1
    assert _hazard(f) == [_reached().text]
    _check_kept(f.place.read_text(encoding="utf-8"))
    assert [l.key for l in f.place_data()] == ["geology", "hazard"]


def test_reached_then_not_reached(tmp_path):
    f = _folder(tmp_path)
    f.add_place_data([_reached()])
    before = f.place.read_text(encoding="utf-8")
    assert f.add_place_data([_nr("2026-11-27")]) == 0
    assert f.place.read_text(encoding="utf-8") == before


def test_not_reached_twice_is_one_line(tmp_path):
    f = _folder(tmp_path)
    f.add_place_data([_nr("2026-11-25")])
    assert f.add_place_data([_nr("2026-11-26")]) == 1
    assert _hazard(f) == [_nr("2026-11-26").text]
    _check_kept(f.place.read_text(encoding="utf-8"))


def test_not_reached_en_and_other_keys(tmp_path):
    f = _folder(tmp_path)
    f.add_place_data([_nr("2026-11-25", "en"), Line("soil", "褐色（出典: 農研機構、確認日 2026-11-25）")])
    f.add_place_data([_reached(), Line("soil", "褐色（出典: 農研機構、確認日 2026-11-26）")])
    assert _hazard(f) == [_reached().text]
    assert [l.text for l in f.place_data() if l.key == "soil"] == [
        "褐色（出典: 農研機構、確認日 2026-11-25）",
        "褐色（出典: 農研機構、確認日 2026-11-26）",
    ]  # 普通の行は今まで通り積もる
    assert [l.text for l in f.place_record()] == ["一つ目の Record の行", "二つ目の Record の行"]
