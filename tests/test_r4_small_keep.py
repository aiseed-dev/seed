# SPDX-License-Identifier: AGPL-3.0-or-later
"""本人の物を失わない（検-061 の 1、2、4、5）: 請求書の下書き、手続きの下書き、lots.md と ledger.md の一行、畑の一覧。"""

from __future__ import annotations

import json
import tomllib

import pytest

from seed import fields, ledger, lots, procedure
from seed.records import Folder

TEXTS = {
    "title": "請求書（下書き）",
    "self_writes": "（本人が書く）",
    "yen": "円",
    "no_tax": "税の計算はしない。",
}


# ---------------------------------------------------------------- 1 請求書の下書き


def test_invoice_draft_is_not_overwritten(tmp_path):
    root = tmp_path
    ledger.add_entry(root, ledger.make_entry("2026-11-03", "sale", 3000, "里芋", to="山田"))
    first, _ = ledger.write_invoice(root, TEXTS, "", "山田", "2026-11", today="2026-11-26")
    assert first.name == "invoice-2026-11-26-山田.md"
    mine = first.read_text(encoding="utf-8") + "- 振込先: 本人が足した行\n"
    first.write_text(mine, encoding="utf-8")
    second, _ = ledger.write_invoice(root, TEXTS, "", "山田", "2026-11", today="2026-11-26")
    third, _ = ledger.write_invoice(root, TEXTS, "", "山田", "2026-11", today="2026-11-26")
    assert first.read_text(encoding="utf-8") == mine  # 本人が足した行は残る
    assert second.name == "invoice-2026-11-26-山田-2.md"
    assert third.name == "invoice-2026-11-26-山田-3.md"
    assert "振込先" not in second.read_text(encoding="utf-8")


def test_invoice_command_says_the_new_path(seedfolder, capsys):
    from seed import cli

    f = str(seedfolder)
    assert cli.main(["init", "--folder", f]) == 0
    add = ["ledger", "add", "--folder", f, "--date", "2026-11-03", "--kind", "sale", "--yen", "3000"]
    assert cli.main([*add, "--what", "里芋", "--to", "山田"]) == 0
    inv = ["ledger", "invoice", "--folder", f, "--to", "山田", "--month", "2026-11"]
    assert cli.main(inv) == 0
    assert cli.main(inv) == 0
    out = capsys.readouterr().out
    assert "山田-2.md" in out


# ---------------------------------------------------------------- 2 手続きの下書きの作り直し

ADDR = "東京都千代田区 丸の内一丁目。地番は公図で確かめる（下書き: place.md の住所の行。国土地理院の逆ジオコーダ）"
ADDR_MINE = (
    "東京都千代田区 丸の内一丁目 1-1（本人が直した）。地番は公図で確かめる"
    "（下書き: place.md の住所の行。国土地理院の逆ジオコーダ）"
)


@pytest.fixture
def filled(monkeypatch):
    got = {"location": ADDR}
    monkeypatch.setattr(procedure, "fill", lambda folder: dict(got))
    return got


def _field(text: str, key: str) -> str:
    for raw in text.splitlines():
        m = procedure.FIELD_RE.match(raw)
        if m and m["key"] == key:
            return m["value"]
    raise AssertionError(key)


def test_draft_keeps_the_value_the_farmer_changed_even_with_the_mark(tmp_path, filled):
    folder = Folder(tmp_path)
    out = procedure.nochi_3jo(folder).out
    draft = out / "draft.md"
    assert _field(draft.read_text(encoding="utf-8"), "location") == ADDR
    draft.write_text(draft.read_text(encoding="utf-8").replace(ADDR, ADDR_MINE), encoding="utf-8")
    procedure.nochi_3jo(folder)
    assert _field(draft.read_text(encoding="utf-8"), "location") == ADDR_MINE
    filled["location"] = ADDR.replace("丸の内一丁目", "丸の内二丁目")  # 記録が変わっても、本人の値のまま
    procedure.nochi_3jo(folder)
    assert _field(draft.read_text(encoding="utf-8"), "location") == ADDR_MINE


def test_draft_follows_the_records_while_the_farmer_has_not_changed_it(tmp_path, filled):
    folder = Folder(tmp_path)
    draft = procedure.nochi_3jo(folder).out / "draft.md"
    new = ADDR.replace("丸の内一丁目", "丸の内二丁目")
    filled["location"] = new
    procedure.nochi_3jo(folder)
    assert _field(draft.read_text(encoding="utf-8"), "location") == new


def test_draft_without_memory_works_as_before(tmp_path, filled):
    """前の版で作った下書き（覚えのファイルが無い）は、今まで通り「（下書き: …）」で終わる欄を置き換える。"""
    folder = Folder(tmp_path)
    out = procedure.nochi_3jo(folder).out
    memo = out / procedure.DRAFTED_FILE
    assert memo.is_file() and json.loads(memo.read_text(encoding="utf-8"))["location"] == ADDR
    memo.unlink()
    draft = out / "draft.md"
    draft.write_text(draft.read_text(encoding="utf-8").replace(ADDR, ADDR_MINE), encoding="utf-8")
    procedure.nochi_3jo(folder)
    assert _field(draft.read_text(encoding="utf-8"), "location") == ADDR


def test_draft_keeps_own_headings_and_lines_before_headings(tmp_path, filled):
    folder = Folder(tmp_path)
    out = procedure.nochi_3jo(folder).out
    for name in ("draft.md", "checklist.md", "sources.md"):
        p = out / name
        text = p.read_text(encoding="utf-8")
        p.write_text(
            "自分の覚え: 父に聞く\n" + text + "\n## メモ\n\n- 窓口は火曜\n素の一行\n",
            encoding="utf-8",
        )
    procedure.nochi_3jo(folder)
    first = {n: (out / n).read_text(encoding="utf-8") for n in ("draft.md", "checklist.md", "sources.md")}
    for name, text in first.items():
        assert "自分の覚え: 父に聞く" in text, name
        assert "## メモ" in text and "- 窓口は火曜" in text and "素の一行" in text, name
        rec = text.index("## Record")
        assert text.index("## メモ") > rec and text.index("- 窓口は火曜") > text.index("## メモ"), name
        assert text.count("## メモ") == 1, name
    procedure.nochi_3jo(folder)  # もう一度作り直しても、同じ形のまま（増えない）
    for name, text in first.items():
        assert (out / name).read_text(encoding="utf-8") == text, name


# ---------------------------------------------------------------- 4 lots.md と ledger.md に一行足す


def test_append_keeps_rare_separators_and_writes_atomically(tmp_path, monkeypatch):
    p = tmp_path / "lots.md"
    mine = "本人の文\x0bタブ\x0c改頁 行の区切り 段落\x1c\x1d\x1e\x85終わり"
    p.write_text(
        f"# 種\n\n{mine}\n\n## Lots\n\n- lot: a | crop: 里芋 | variety: 土垂 | place: 畑 | year: 2026\n",
        "utf-8",
    )
    from seed import records

    used = []
    real = records.write_atomic

    def spy(path, text):
        used.append(path)
        real(path, text)

    monkeypatch.setattr(records, "write_atomic", spy)
    lots.append_to_section(p, "Lots", "- lot: b | crop: 大豆 | variety: 丹波 | place: 畑 | year: 2026")
    assert used == [p]
    text = p.read_bytes().decode("utf-8")
    assert mine in text
    assert text.endswith("- lot: b | crop: 大豆 | variety: 丹波 | place: 畑 | year: 2026\n")
    assert text.index("lot: a") < text.index("lot: b")


def test_append_keeps_crlf_lines_of_the_farmer(tmp_path):
    """\\r\\n で書いた本人の行も、読める形のまま残る（行は \\n で分け、行の終わりの \\r だけを外して見出しを見る）。"""
    p = tmp_path / "ledger.md"
    p.write_bytes("# 帳簿\r\n\r\n## Ledger\r\n\r\n- 2026-11-01 | sale | 100 | 里芋\r\n".encode())
    lots.append_to_section(p, "Ledger", "- 2026-11-02 | sale | 200 | 大豆")
    got = [e.what for e in ledger.read_entries(p)]
    assert got == ["里芋", "大豆"]
    assert p.read_text(encoding="utf-8").count("## Ledger") == 1


# ---------------------------------------------------------------- 5 畑の一覧の切り替え

TOML = """# 本人の注釈: 畑の一覧
current = "a"  # 今の畑
owner = "me"

[[field]]
name = "a"  # 東の畑
folder = "~/a"
extra = 1

[[field]]
name = "b"
folder = "~/b"
"""


def test_switch_changes_only_the_current_line(tmp_path):
    p = tmp_path / "fields.toml"
    p.write_text(TOML, encoding="utf-8")
    fields.switch_field("b", p)
    text = p.read_text(encoding="utf-8")
    assert text == TOML.replace('current = "a"', 'current = "b"')
    assert tomllib.loads(text)["current"] == "b"


def test_switch_without_current_line_adds_one(tmp_path):
    p = tmp_path / "fields.toml"
    body = TOML.replace('current = "a"  # 今の畑\n', "")
    p.write_text(body, encoding="utf-8")
    fields.switch_field("b", p)
    text = p.read_text(encoding="utf-8")
    assert "# 本人の注釈" in text and "extra = 1" in text and 'owner = "me"' in text
    assert fields.load_fields(p).current == "b"


def test_remember_known_folder_keeps_notes(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "b").mkdir()
    p = tmp_path / "fields.toml"
    p.write_text(TOML, encoding="utf-8")
    assert fields.remember_folder(tmp_path / "b", p) == "b"
    assert p.read_text(encoding="utf-8") == TOML.replace('current = "a"', 'current = "b"')


def test_switch_with_unreadable_list_still_refuses(tmp_path):
    p = tmp_path / "fields.toml"
    p.write_text('current = "a"\n[[field]\nname = "a"\n', encoding="utf-8")
    before = p.read_text(encoding="utf-8")
    with pytest.raises(fields.FieldsUnreadable):
        fields.save_fields(fields.Fields(current="b", fields=[fields.Field("b", "~/b")]), p)
    assert p.read_text(encoding="utf-8") == before


def test_adding_a_field_still_writes_the_whole_list(tmp_path):
    """足す（current を替えるだけでない）時は、今まで通り決まった形で書く。"""
    p = tmp_path / "fields.toml"
    p.write_text(TOML, encoding="utf-8")
    fl = fields.load_fields(p)
    fl.add("c", "~/c")
    fields.save_fields(fl, p)
    assert fields.load_fields(p).names == ["a", "b", "c"]
