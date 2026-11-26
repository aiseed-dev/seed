# SPDX-License-Identifier: AGPL-3.0-or-later
"""検-054: TOML に書く字の逃がし方と、読めない一覧を空として上書きしない事。

畑の一覧の置き場は conftest の fields_in_tmp（SEED_FIELDS）で tmp に向く。本物の ~/.config/seed は触らない。
"""

import tomllib

import pytest

from seed import fields as fields_mod
from seed import settings as settings_mod

CONTROLS = [chr(c) for c in range(0x20)] + ["\x7f"]


@pytest.mark.parametrize("ch", CONTROLS)
def test_toml_str_round_trip(ch):
    v = f'a{ch}b"\\c'
    text = f"x = {settings_mod._toml_str(v)}\n"
    assert tomllib.loads(text)["x"] == v
    assert ch not in settings_mod._toml_str(v)  # 制御の字は、そのままでは書かない


def test_toml_str_keeps_old_escapes():
    assert settings_mod._toml_str('a"b\\c\nd\te') == '"a\\"b\\\\c\\nd\\te"'
    assert settings_mod._toml_str("畑\x7f") == '"畑\\u007f"'


def test_fields_with_del_round_trip(fields_in_tmp):
    fl = fields_mod.Fields()
    fl.add("real1", "~/a")
    fl.add("bad\x7f", "~/b\x00")
    fl.use("bad\x7f")
    fields_mod.save_fields(fl)
    back = fields_mod.load_fields()
    assert back == fl


def test_unreadable_list_is_not_overwritten(fields_in_tmp, capsys):
    fields_in_tmp.parent.mkdir(parents=True)
    broken = 'current = "real1"\n[[field]]\nname = "real1"\nfolder = "~/a"\n[[field]]\nname = "bad\x7f"\n'
    fields_in_tmp.write_text(broken, encoding="utf-8")
    fl = fields_mod.load_fields()  # 読むだけの所は、今まで通り一行知らせて空
    assert fl.fields == [] and "読めない" in capsys.readouterr().err
    fl.add("other", "~/o")
    with pytest.raises(fields_mod.FieldsUnreadable) as e:
        fields_mod.save_fields(fl)
    assert str(fields_in_tmp) in str(e.value)
    assert fields_in_tmp.read_text(encoding="utf-8") == broken
    with pytest.raises(fields_mod.FieldsUnreadable):
        fields_mod.remember_folder(fields_in_tmp.parent)
    assert fields_in_tmp.read_text(encoding="utf-8") == broken
    assert not [p for p in fields_in_tmp.parent.iterdir() if p.name.endswith(".tmp")]


def test_first_list_is_written(fields_in_tmp):
    assert not fields_in_tmp.exists()
    fl = fields_mod.load_fields()
    fl.add("a", "~/a")
    fields_mod.save_fields(fl)
    assert fields_mod.load_fields().names == ["a"]
