# SPDX-License-Identifier: AGPL-3.0-or-later
"""畑の一覧 fields.toml（docs/記録の形.md §19、設計書 §5.8）。

プロジェクトフォルダー（記録のフォルダー）一つが一つの畑。畑が二つ以上ある時は、名を付けて一覧に書き、切り替える。
場所は SEED_FIELDS → 今の ID の置き場（ids.py。初めの ID は ~/.config/seed/fields.toml）。秘密は入れない（名とフォルダーと current だけ）。
無ければ空の一覧で、今まで通り --folder / SEED_FOLDER / 既定 ~/seed。
フォルダーを決める順: --folder > 今いるフォルダー（seed.toml がある時。Claude Code と同じ）
> --field > current > SEED_FOLDER > 既定。
書くのは tomllib が読める素の形だけ（current = "..." と [[field]] の並び）。

11-07 から（設計書 §5.12）: この一覧はプロジェクトの一覧（seed project）。一つのプロジェクトの中の畑は
fields/<名>/ で、今の畑は seed.toml の field。--field は、プロジェクトに fields/<名> が在ればその畑、無ければ一覧の名。
"""

from __future__ import annotations

import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import ids as ids_mod
from . import settings as settings_mod

ENV_FIELDS = "SEED_FIELDS"
DEFAULT_FIELDS = "~/.config/seed/fields.toml"


class FieldsUnreadable(OSError):
    """一覧のファイルが在るのに読めない。書けば前の名が全部消えるので、書かずに止める（検-054）。"""


class UnknownField(KeyError):
    """一覧に無い畑の名。"""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


@dataclass
class Field:
    name: str
    folder: str  # 書いたままの形（~ を含んでよい）

    @property
    def path(self) -> Path:
        return Path(self.folder).expanduser()


@dataclass
class Fields:
    current: str = ""
    fields: list[Field] = field(default_factory=list)

    def get(self, name: str) -> Field | None:
        return next((f for f in self.fields if f.name == name), None)

    @property
    def names(self) -> list[str]:
        return [f.name for f in self.fields]

    def add(self, name: str, folder: str) -> None:
        """足す。同じ名があればフォルダーを書き換える（並びは変えない）。"""
        old = self.get(name)
        if old is not None:
            old.folder = folder
        else:
            self.fields.append(Field(name, folder))

    def use(self, name: str) -> Field:
        f = self.get(name)
        if f is None:
            raise UnknownField(name)
        self.current = name
        return f

    def render(self) -> str:
        out = []
        if self.current:
            out += [f"current = {_toml_str(self.current)}", ""]
        for f in self.fields:
            out += ["[[field]]", f"name = {_toml_str(f.name)}", f"folder = {_toml_str(f.folder)}", ""]
        return "\n".join(out).rstrip("\n") + "\n" if out else ""

    @classmethod
    def parse(cls, text: str) -> Fields:
        data = tomllib.loads(text)
        items = data.get("field") or []
        fl = cls(current=str(data.get("current") or ""))
        for it in items if isinstance(items, list) else []:
            if isinstance(it, dict) and it.get("name") and it.get("folder"):
                fl.add(str(it["name"]), str(it["folder"]))
        return fl


def _toml_str(v: str) -> str:
    # settings と同じ書き方（制御の字を逃がす所も同じにするため、settings の物を使う）
    return settings_mod._toml_str(v)


def fields_path(path: Path | str | None = None) -> Path:
    """一覧の置き場。path → SEED_FIELDS → 今の ID の fields.toml（設計書 §5.28。初めの ID は ~/.config/seed/fields.toml）。"""
    got = path or os.environ.get(ENV_FIELDS)
    if got:
        return Path(got).expanduser()
    return ids_mod.current_dir() / ids_mod.FIELDS_FILE


def load_fields(path: Path | str | None = None) -> Fields:
    """一覧を読む。無ければ空。読めなければ一行知らせて空。"""
    p = fields_path(path)
    try:
        return Fields.parse(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Fields()
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        print(f"seed: {p} を読めない（{type(e).__name__}）。畑の一覧は空として扱う", file=sys.stderr)
        return Fields()


def save_fields(fl: Fields, path: Path | str | None = None) -> Path:
    """一覧を書く（秘密ではないので普通の許可）。

    在る一覧が読めない時は書かずに FieldsUnreadable（読めない一覧は load_fields が空として返すので、そのまま書くと
    足した一つだけが残り、前の名が全部消える。検-054）。一覧が無い時（初めて）は今まで通り書く。
    畑の並びが前と同じ（切り替えだけ）なら、current の行だけを替え、本人の注釈の行と知らない鍵を残す（_with_current）。
    畑を足す・替える時は、今まで通り決まった形で書き直す。
    """
    p = fields_path(path)
    old_text: str | None = None
    try:
        old_text = p.read_text(encoding="utf-8")
        old = Fields.parse(old_text)
    except FileNotFoundError:
        old = None
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise FieldsUnreadable(
            f"{p} を読めない（{type(e).__name__}）ので、畑の一覧を書きません。ファイルを直してから、もう一度してください"
        ) from e
    text = None
    if old is not None and old_text is not None and old.fields == fl.fields:
        # 切り替えだけ。本人の注釈と知らない鍵を残す（検-061 の 5）
        text = _with_current(old_text, fl.current)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(fl.render() if text is None else text, encoding="utf-8")
    os.replace(tmp, p)
    return p


# 上の段（最初の [表] より前）の current の行。値は TOML の一行の字（"…" か '…'）
CURRENT_RE = re.compile(
    r"""^(?P<head>[ \t]*current[ \t]*=[ \t]*)(?P<value>"(?:[^"\\\n]|\\.)*"|'[^'\n]*')(?P<tail>.*)$"""
)
TABLE_RE = re.compile(r"^[ \t]*\[")


def _with_current(text: str, current: str) -> str | None:
    """text の current の行の値だけを替えた文（行の後ろの注釈も残す）。current の行が無ければ、最初の [表] の前に足す。

    替えた文を読み直し、current のほかが前と同じに読める時だけ返す。合わない（複数行の字の中など）時は None
    （呼ぶ側は今まで通り決まった形で書く）。
    """
    if not current:
        return None
    lines = text.split("\n")
    top = next((i for i, raw in enumerate(lines) if TABLE_RE.match(raw)), len(lines))
    at = next((i for i in range(top) if CURRENT_RE.match(lines[i])), None)
    if at is not None:
        m = CURRENT_RE.match(lines[at])
        lines[at] = f"{m['head']}{_toml_str(current)}{m['tail']}"
    elif top < len(lines):
        lines[top:top] = [f"current = {_toml_str(current)}", ""]
    else:  # 表が無い。終わりの改行の前に足す
        end = len(lines) - 1 if lines and lines[-1] == "" else len(lines)
        lines[end:end] = [f"current = {_toml_str(current)}"]
    new = "\n".join(lines)
    try:
        before, after = tomllib.loads(text), tomllib.loads(new)
    except tomllib.TOMLDecodeError:
        return None
    before.pop("current", None)
    got = after.pop("current", None)
    return new if got == current and before == after else None


def chosen(field: str | None = None, folder: str | None = None, path: Path | str | None = None) -> str | None:
    """--folder と今いるフォルダーと --field と current から決まるフォルダー。どれも無ければ None（settings の既定に任せる）。

    一覧に無い名の --field は UnknownField。current が一覧に無い名なら、無い物として扱う。
    """
    if folder:
        return folder
    here = Path.cwd()
    if (here / "seed.toml").is_file():  # seed のプロジェクトの中にいれば、そのフォルダーが開く
        return str(here)
    fl = load_fields(path)
    if field:
        f = fl.get(field)
        if f is None:
            raise UnknownField(field)
        return str(f.path)
    cur = fl.get(fl.current) if fl.current else None
    return str(cur.path) if cur else None


def split_field(folder: Path | str) -> tuple[Path, str | None]:
    """畑のフォルダー <プロジェクト>/fields/<名>（その中に seed.toml が無く、プロジェクトに在る）なら (プロジェクト, 名)。

    それ以外は (folder, None)。
    """
    p = Path(folder).expanduser()
    if (
        not (p / settings_mod.FILENAME).is_file()
        and p.parent.name == settings_mod.FIELDS_DIR
        and (p.parent.parent / settings_mod.FILENAME).is_file()
    ):
        return p.parent.parent, p.name
    return p, None


def _has_field(project: Path, name: str) -> bool:
    return (project / settings_mod.FIELDS_DIR / name).is_dir()


def locate(
    field: str | None = None, folder: str | None = None, path: Path | str | None = None
) -> tuple[str | None, str | None]:
    """(プロジェクトフォルダー, この回の畑の名)。プロジェクトが None なら settings の既定。

    プロジェクトの順は chosen と同じ。畑のフォルダーを指す --folder や今いるフォルダーは、そのプロジェクトとその畑。
    --field は、プロジェクトに fields/<名> が在ればその畑、無ければ前の意味（一覧の名。一覧にも無ければ UnknownField）。
    """
    if folder:
        project, name = split_field(folder)
        if name is None and field and _has_field(project, field):
            name = field
        return (str(project) if name else folder), name
    here = Path.cwd()
    if not (here / settings_mod.FILENAME).is_file():
        project, name = split_field(here)
        if name is not None:
            return str(project), (field if field and _has_field(project, field) else name)
    base = chosen(None, None, path)
    project, name = split_field(Path(base) if base else settings_mod.default_folder())
    if field and _has_field(project, field):
        return (str(project) if base or name else None), field
    if name is not None and not field:  # 既定（SEED_FOLDER）が畑のフォルダー
        return str(project), name
    got = chosen(field, None, path)
    return got, None


def resolve(field: str | None = None, folder: str | None = None, path: Path | str | None = None) -> Path:
    """記録のフォルダー。プロジェクトは --folder > 今いるフォルダー（seed.toml がある）> --field > current
    > SEED_FOLDER > 既定 ~/seed。プロジェクトに fields/ があり、畑（--field か seed.toml の field）が在ればその畑の
    フォルダー。field が空ならプロジェクト全体で、プロジェクトフォルダー。"""
    got, name = locate(field, folder, path)
    project = Path(got).expanduser() if got else settings_mod.default_folder()
    name = name or settings_mod.read_field(project)
    if name and _has_field(project, name):
        return project / settings_mod.FIELDS_DIR / name
    return project


def switch_field(name: str, path: Path | str | None = None) -> Path:
    """アプリの切り替え: current を name にして書き、その畑のフォルダーを返す（Flet に依らない）。"""
    fl = load_fields(path)
    f = fl.use(name)
    save_fields(fl, path)
    return f.path


def selected_name(fl: Fields, root: Path) -> str | None:
    """今のフォルダー root に当たる畑の名（無ければ current、それも無ければ None）。"""
    root = Path(root).expanduser()
    for f in fl.fields:
        try:
            if f.path.resolve() == root.resolve():
                return f.name
        except OSError:
            continue
    return fl.current if fl.get(fl.current) else None


def name_of(fl: Fields, root: Path) -> str | None:
    """root と同じフォルダーの畑の名。無ければ None（current には倒れない。上の端に出す名はこれ）。"""
    root = Path(root).expanduser()
    for f in fl.fields:
        try:
            if f.path.resolve() == root.resolve():
                return f.name
        except OSError:
            continue
    return None


def _home_form(folder: Path) -> str:
    """書く形: ホームの下なら ~ に替える（folder_label と同じ）。"""
    home = Path.home()
    try:
        return f"~/{folder.relative_to(home).as_posix()}"
    except ValueError:
        return str(folder)


def remember_folder(folder: str | Path, path: Path | str | None = None, make_current: bool = True) -> str:
    """アプリで開いたフォルダーを一覧に覚え、current にして書く。畑の名を返す（Flet に依らない）。

    同じフォルダー（書き方が違っても）が一覧にあればその名を使い、無ければフォルダー名で足す。
    名が別のフォルダーで使われていれば「親の名/名」、それも使われていれば「名 2」「名 3」…。
    make_current が偽なら、一覧に足すだけで current は替えない（ID を替える時の、開いていた記録。設計書 §5.28）。
    """
    given = Path(folder).expanduser()
    target = given.resolve()
    fl = load_fields(path)
    name = ""
    for f in fl.fields:
        try:
            same = f.path.resolve() == target
        except OSError:
            continue
        if same:
            name = f.name
            break
    if not name:
        base = given.name if given.name not in ("", ".", "..") else target.name or str(target)
        name = base
        if fl.get(name) is not None and target.parent.name:
            name = f"{target.parent.name}/{base}"
        n = 2
        stem = name
        while fl.get(name) is not None:
            name = f"{stem} {n}"
            n += 1
        fl.add(name, _home_form(given))
    if make_current:
        fl.use(name)
    save_fields(fl, path)
    return name
