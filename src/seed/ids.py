# SPDX-License-Identifier: AGPL-3.0-or-later
"""ID の一覧 ids.toml（設計書 §5.28）。アプリと PC の命令で ID を替える。

ID ごとに送り先（seed.toml の server_url と credentials.toml の token）、畑の一覧 fields.toml、記録のフォルダーが別。
場所は SEED_IDS → ~/.config/seed/ids.toml。秘密は入れない（番号、名、記録のフォルダー、今の ID だけ）。
一覧の初めの ID は今の形のまま（~/.config/seed/ の fields.toml と credentials.toml、今の記録のフォルダー）。
足した ID は ~/.config/seed/ids/<番号>/ に自分の fields.toml と credentials.toml を持つ。
一覧が無い時は、初めの ID 一つだけ在るとみなす（今までと同じ道）。読めない時も初めの ID として動き、書かない。
初めの ID は外せない（外すと、次の ID が今の形の置き場を指す事になる）。
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ENV_IDS = "SEED_IDS"
DEFAULT_IDS = "~/.config/seed/ids.toml"
IDS_DIR = "ids"  # 足した ID の置き場（ids.toml の隣）
ID_RE = re.compile(r"^[a-z0-9]{8,32}$")  # 道に使うので、アプリが作る形だけ
FIELDS_FILE = "fields.toml"
CREDENTIALS_FILE = "credentials.toml"
CONSENT_FILE = "consent.toml"  # 外の AI に送ってよいかの答え（設計書 §5.30 の 1）。秘密ではない
_TOLD: set[Path] = set()  # 読めないと知らせた一覧
_ADDING: set[str] = set()  # 足している最中の番号（一覧に入る前に秘密を置くので、外した ID と見なさない）


class IdsUnreadable(OSError):
    """一覧のファイルが在るのに読めない（TOML でない、形が違う）。書けば前の ID が消えるので、書かずに止める。"""


class IdsShape(ValueError):
    """TOML としては読めるが、一覧の形でない（知らない表、道に使えない番号、二つ目の同じ番号、印の無い初めの ID）。"""


class _Changed(Exception):
    """読んだ後に、ほかの過程が一覧を書いた（読み直してからする）。"""


class FolderOverlap(ValueError):
    """記録のフォルダーが、ほかの ID の記録のフォルダーと重なる。"""

    def __init__(self, folder: Path, other: Ident) -> None:
        super().__init__(f"{folder} は ID「{other.name or other.id}」の記録のフォルダーと重なる")
        self.folder = folder
        self.other = other  # 重なった ID（初めの ID は名が空の事がある）


_SCALAR = (str, int, float, bool)  # 知らない鍵で、そのまま書き戻せる物
_MISSING = "\0missing"  # 読んだ時にファイルが無かった印（Ids.seen）


@dataclass
class Ident:
    id: str
    name: str = ""  # 見せるためだけ
    folder: str = ""  # 記録のフォルダー（書いたままの形）。初めの ID は空で、今の決め方のまま
    extra: dict = field(default_factory=dict, compare=False)  # 知らない鍵（書き戻す）

    @property
    def path(self) -> Path | None:
        return Path(self.folder).expanduser() if self.folder else None


@dataclass
class Ids:
    current: str = ""
    items: list[Ident] = field(default_factory=list)
    broken: bool = False  # 在るのに読めなかった（書かない）
    first_id: str = ""  # 初めの ID の番号（上の段の first。並びの一番目では決めない）
    extra: dict = field(default_factory=dict, compare=False)  # 上の段の知らない鍵（書き戻す）
    seen: str | None = field(default=None, compare=False)  # 読んだ時の中身（書く前に比べる。None は比べない）

    def get(self, ident: str) -> Ident | None:
        return next((i for i in self.items if i.id == ident), None)

    @property
    def first(self) -> Ident | None:
        return self.get(self.first_id) if self.first_id else (self.items[0] if self.items else None)

    @property
    def now(self) -> Ident | None:
        """今の ID。current が一覧に無ければ初めの ID。"""
        return self.get(self.current) or self.first

    def is_first(self, ident: str) -> bool:
        return self.first is not None and self.first.id == ident

    def render(self) -> str:
        out = ["# seed の ID の一覧（設計書 §5.28）。秘密は入れない。first の ID は今の形の置き場"]
        if self.current:
            out += [f"current = {_toml_str(self.current)}"]
        if self.first is not None:
            out += [f"first = {_toml_str(self.first.id)}"]
        out += [f"{k} = {_toml_value(v)}" for k, v in self.extra.items()]
        for i in self.items:
            out += ["", "[[id]]", f"id = {_toml_str(i.id)}", f"name = {_toml_str(i.name)}"]
            out += [f"folder = {_toml_str(i.folder)}"]
            out += [f"{k} = {_toml_value(v)}" for k, v in i.extra.items()]
        return "\n".join(out) + "\n"

    @classmethod
    def parse(cls, text: str) -> Ids:
        """読む。形が違えば IdsShape（読み飛ばして書くと、飛ばした段が消えるので。検-122）。"""
        data = tomllib.loads(text)
        cur, first = data.pop("current", ""), data.pop("first", "")
        items = data.pop("id", [])
        if not isinstance(cur, str) or not isinstance(first, str) or not isinstance(items, list):
            raise IdsShape("current、first は字、id は [[id]] の並び")
        got = cls(current=cur)
        got.extra = _extra(data, "上の段")
        for it in items:
            if not isinstance(it, dict):
                raise IdsShape("[[id]] でない段")
            it = dict(it)
            ident, name, folder = it.pop("id", ""), it.pop("name", ""), it.pop("folder", "")
            if not all(isinstance(v, str) for v in (ident, name, folder)):
                raise IdsShape("id、name、folder は字")
            if not ID_RE.match(ident):
                raise IdsShape(f"道に使えない番号 {ident!r}")
            if got.get(ident) is not None:
                raise IdsShape(f"二つ目の同じ番号 {ident!r}")
            got.items.append(Ident(ident, name, folder, _extra(it, ident)))
        if first and got.get(first) is None:
            raise IdsShape(f"初めの ID {first!r} の段が無い")
        if len(got.items) > 1 and not first:
            # 並びで決めると、段の順を替えただけで、ほかの ID が今の形の置き場を指す（検-122 の確かめ直し）。
            # アプリは段が二つ以上の一覧に必ず first を書くので、無いのは手で消した時だけ
            raise IdsShape("段が二つ以上で、初めの ID の印 first が無い")
        if got.items:
            got.first_id = first or got.items[0].id  # 段が一つなら、それが初めの ID
        return got


def _extra(data: dict, where: str) -> dict:
    """知らない鍵。字や数ならそのまま残し、表や並びは IdsShape（[[ids]] の様な書き違い）。"""
    for k, v in data.items():
        if not isinstance(v, _SCALAR):
            raise IdsShape(f"{where} の知らない表か並び {k!r}")
    return dict(data)


def _toml_str(v: str) -> str:
    # settings._toml_str と同じ（settings は ids を読むので、ここでは読まない）
    return json.dumps(str(v), ensure_ascii=False).replace("\x7f", "\\u007f")


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    return _toml_str(v)


def ids_path(path: Path | str | None = None) -> Path:
    return Path(path or os.environ.get(ENV_IDS) or DEFAULT_IDS).expanduser()


def base_dir() -> Path:
    """初めの ID の置き場（ids.toml の在る所。既定は ~/.config/seed）。"""
    return ids_path().parent


_BAD = (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, IdsShape)


def load_ids(path: Path | str | None = None) -> Ids:
    """一覧を読む。無ければ空（初めの ID 一つだけ）。読めない・形が違えば一行知らせて、broken の空。"""
    p = ids_path(path)
    try:
        text = p.read_text(encoding="utf-8")
        got = Ids.parse(text)
    except FileNotFoundError:
        return Ids(seen=_MISSING)
    except _BAD as e:
        if p not in _TOLD:  # 道を引くたびに読むので、知らせるのは一度だけ
            _TOLD.add(p)
            print(f"seed: {p} を読めない（{type(e).__name__}: {e}）。初めの ID として動く", file=sys.stderr)
        return Ids(broken=True)
    got.seen = text
    return got


def _unreadable(p: Path, e: BaseException) -> IdsUnreadable:
    return IdsUnreadable(
        f"{p} を読めない（{type(e).__name__}）ので、ID の一覧を書きません。ファイルを直してから、もう一度してください"
    )


def save_ids(got: Ids, path: Path | str | None = None, text: str | None = None) -> Path:
    """一覧を書く（秘密ではないので普通の許可）。text を渡すと、その文を書く（current の行だけを替えた物）。

    在る一覧が読めない・形が違う時は書かずに IdsUnreadable。got.seen（読んだ時の中身）が今の中身と違えば、
    ほかの過程が書いたので _Changed（呼ぶ側が読み直してからする。検-123 の 6）。
    """
    p = ids_path(path)
    try:
        now = p.read_text(encoding="utf-8")
        Ids.parse(now)
    except FileNotFoundError:
        now = _MISSING
    except _BAD as e:
        raise _unreadable(p, e) from e
    if got.seen is not None and now != got.seen:
        raise _Changed
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{secrets.token_hex(8)}.tmp")
    tmp.write_text(got.render() if text is None else text, encoding="utf-8")
    os.replace(tmp, p)
    return p


TRIES = 5  # ほかの過程と書き合った時に、読み直す数


def _change(fn):
    """一覧を読み、fn(got) で替えて書く。読んだ後にほかの過程が書いていれば、読み直して fn からし直す。

    fn は got を替え、(返す値, 書く文 or None) を返す。読めない一覧は書かずに IdsUnreadable。
    """
    for _ in range(TRIES):
        got = load_ids()
        if got.broken:
            p = ids_path()
            raise _unreadable(p, IdsShape("broken"))
        out, text = fn(got)
        try:
            save_ids(got, text=text)
        except _Changed:
            continue
        return out
    raise IdsUnreadable(f"{ids_path()} がほかで書き替わり続けたので、書きませんでした。もう一度してください")


def dir_of(got: Ids, ident: str) -> Path:
    """その ID の fields.toml と credentials.toml の置き場。初めの ID（と一覧が無い時）は base_dir()。"""
    if not got.items or got.is_first(ident) or not ID_RE.match(ident):
        return base_dir()
    return base_dir() / IDS_DIR / ident


def current_dir() -> Path:
    """今の ID の置き場。一覧が無い・読めない・今の ID が初めの ID なら base_dir()（今までと同じ）。"""
    got = load_ids()
    now = got.now
    return dir_of(got, now.id) if now is not None else base_dir()


def current_folder() -> Path | None:
    """足した ID の記録のフォルダー（その ID の畑の一覧に今のプロジェクトが無い時の既定）。初めの ID は None。"""
    got = load_ids()
    now = got.now
    if now is None or got.is_first(now.id):
        return None
    return now.path


# ---------------------------------------------------------------- 記録のフォルダーから ID を引く（検-120）


def _resolved(p: Path) -> Path | None:
    try:
        return Path(p).expanduser().resolve()
    except OSError:
        return None


def _with_roots(paths: list[Path]) -> list[Path]:
    """paths と、その中の畑のフォルダー（<プロジェクト>/fields/<名>）のプロジェクトの根。

    設定（seed.toml と秘密）はプロジェクトの根で読むので、畑のフォルダーが一覧に在れば、根もその ID の物
    （根が誰の物でもないと、今の ID の秘密で開く。検-120 の確かめ直し）。
    """
    from . import fields as fields_mod

    out = []
    for p in paths:
        out.append(p)
        root, name = fields_mod.split_field(p)
        if name is not None:
            out.append(root)
    return out


def _owned(got: Ids, ident: Ident) -> list[Path]:
    """その ID の記録のフォルダー（ids.toml の物、その ID の畑の一覧の物、初めの ID は既定の ~/seed も）。

    畑のフォルダーは、そのプロジェクトの根も数える。SEED_FOLDER は見ない（どの ID でも既定を替える物で、ある ID の物ではない）。
    """
    from . import fields as fields_mod
    from . import settings as settings_mod

    out = [ident.path] if ident.path else []
    out += [f.path for f in fields_mod.load_fields(dir_of(got, ident.id) / FIELDS_FILE).fields]
    if not got.items or got.is_first(ident.id):
        out.append(Path(settings_mod.DEFAULT_FOLDER).expanduser())
    return [r for r in map(_resolved, _with_roots(out)) if r is not None]


def owner_of(folder: Path | str, got: Ids | None = None) -> Ident | None:
    """記録のフォルダー folder を持つ ID（folder がその ID の記録のフォルダーと同じか、その中）。

    今の ID を先に見る。どの ID の物でもなければ None。一覧が無い時は、初めの ID（番号は空）の物かを見る。
    """
    got = got if got is not None else load_ids()
    if got.broken:
        return None
    target = _resolved(Path(folder))
    if target is None:
        return None
    owners = got.items or [Ident("")]
    now = got.now
    order = ([now] if now is not None else []) + [i for i in owners if i is not now]
    for ident in order:
        for f in _owned(got, ident):
            if target == f or target.is_relative_to(f):
                return ident
    return None


def ident_for(folder: Path | str) -> str:
    """folder を持つ ID の番号。どの ID の物でもなければ今の ID の番号。一覧が無い（読めない）時は空。"""
    got = load_ids()
    if not got.items:
        return ""
    owner = owner_of(folder, got)
    if owner is not None and owner.id:
        return owner.id
    return got.now.id if got.now is not None else ""


def dir_for(ident: str) -> Path:
    """番号 ident の ID の置き場（空や、一覧に無い番号の時の決め方は dir_of と同じ）。"""
    return dir_of(load_ids(), ident)


def dir_for_folder(folder: Path | str) -> Path:
    """記録のフォルダー folder を持つ ID の置き場。どの ID の物でもなければ今の ID の置き場。"""
    got = load_ids()
    if not got.items:
        return base_dir()
    owner = owner_of(folder, got) or got.now
    return dir_of(got, owner.id) if owner is not None else base_dir()


def credentials_file(ident: str) -> Path:
    """その ID の秘密の置き場。SEED_CREDENTIALS が在れば、どの ID でもそれ（設計書 §5.28）。"""
    from . import settings as settings_mod

    env = os.environ.get(settings_mod.ENV_CREDENTIALS)
    return Path(env).expanduser() if env else dir_for(ident) / CREDENTIALS_FILE


def consent_file(ident: str) -> Path:
    """その ID の、外の AI に送ってよいかの答え（設計書 §5.30 の 1）。SEED_CREDENTIALS が在っても ID ごと。"""
    return dir_for(ident) / CONSENT_FILE


def fields_file(ident: str) -> Path:
    """その ID の畑の一覧。SEED_FIELDS が在れば、どの ID でもそれ。"""
    env = os.environ.get("SEED_FIELDS")  # fields.ENV_FIELDS（fields は ids を読むので、ここでは読まない）
    return Path(env).expanduser() if env else dir_for(ident) / FIELDS_FILE


def record_folder(ident: str) -> Path:
    """その ID の既定の記録のフォルダー。SEED_FOLDER → 足した ID の folder → ~/seed（初めの ID）。"""
    from . import settings as settings_mod

    env = os.environ.get(settings_mod.ENV_FOLDER)
    if env:
        return Path(env).expanduser()
    got = load_ids()
    it = got.get(ident) if ident else None
    if it is not None and not got.is_first(it.id) and it.path is not None:
        return it.path
    return Path(settings_mod.DEFAULT_FOLDER).expanduser()


def claim(ident: str, folder: Path | str) -> bool:
    """folder がどの ID の物でもなければ、ident の ID の畑の一覧に足す。覚えたか。

    --folder や今いるフォルダーで開いただけの記録を、その ID の物にする（重なりの確かめが知る。検-120 の 4）。
    一覧の current は替えない（試しに開いた記録を、フォルダーを指さない命令や次のアプリが開かない様に。戻った時に
    開く記録は窓が覚える。検-123 の確かめ直し）。ident が空（一覧がまだ無い）なら初めの ID の置き場。
    一覧から外された ID には書かない。
    """
    from . import fields as fields_mod

    got = load_ids()
    if got.broken or owner_of(folder, got) is not None:
        return False
    if ident and got.get(ident) is None:
        return False  # 外された ID（その置き場をまた作らない）
    fields_mod.remember_folder(folder, dir_of(got, ident) / FIELDS_FILE, make_current=False)
    return True


def removed_place(path: Path | str) -> bool:
    """path が、一覧に無い ID の置き場（base_dir()/ids/<番号>/）の中か。

    外した ID の秘密を、古い設定から書き戻して、また作らないため（検-123 の確かめ直し）。一覧が読めない時は
    知れないので False。足している最中の番号も False。
    """
    try:
        rel = Path(path).expanduser().resolve().relative_to((base_dir() / IDS_DIR).resolve())
    except (ValueError, OSError):
        return False
    if not rel.parts or rel.parts[0] in _ADDING:
        return False
    got = load_ids()
    return not got.broken and got.get(rel.parts[0]) is None


def new_id(got: Ids) -> str:
    while True:
        ident = secrets.token_hex(4)  # 8 字。番号は見せない
        if got.get(ident) is None:
            return ident


def default_folder(ident: str) -> Path:
    """足す ID の記録のフォルダーの既定。スマートフォンでは家がアプリの置き場なので、その中に作る。"""
    return Path.home() / f"seed-{ident}"


def _home_form(folder: Path) -> str:
    home = Path.home()
    try:
        return f"~/{folder.relative_to(home).as_posix()}"
    except ValueError:
        return str(folder)


def _folders_of(got: Ids, ident: Ident) -> list[Path]:
    """その ID が使う記録のフォルダー（ids.toml の物、畑の一覧の物、初めの ID は今の既定も）。"""
    from . import fields as fields_mod
    from . import settings as settings_mod

    out = [ident.path] if ident.path else []
    fl = fields_mod.load_fields(dir_of(got, ident.id) / FIELDS_FILE)
    out += [f.path for f in fl.fields]
    if got.is_first(ident.id) or not got.items:
        out.append(Path(os.environ.get(settings_mod.ENV_FOLDER) or settings_mod.DEFAULT_FOLDER).expanduser())
    return _with_roots(out)  # 畑のフォルダーは、そのプロジェクトの根も（設定を共にするので）


def _overlaps(a: Path, b: Path) -> bool:
    try:
        a, b = a.resolve(), b.resolve()
    except OSError:
        return False
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def check_folder(got: Ids, folder: Path, skip: str = "") -> None:
    """folder がほかの ID の記録のフォルダーと重なれば FolderOverlap（同じか、中か、外）。"""
    owners = got.items or [Ident("", "")]  # 一覧が無い時は、初めの ID 一つ
    for ident in owners:
        if ident.id and ident.id == skip:
            continue
        for other in _folders_of(got, ident):
            if _overlaps(folder, other):
                raise FolderOverlap(folder, ident)


def _with_first(got: Ids, first_name: str) -> None:
    """一覧がまだ無ければ、初めに今の形の ID を一つ置く（印 first を付ける）。"""
    if not got.items:
        first = Ident(new_id(got), first_name)
        got.items.append(first)
        got.first_id = first.id


def add(name: str, folder: Path | str | None = None, first_name: str = "") -> Ident:
    """ID を足して今の ID にする。記録のフォルダーを作り、自分の fields.toml と credentials.toml（600）を置く。

    一覧が無ければ、初めに今の形の ID を一つ置く（first_name）。読めない一覧には書かない（IdsUnreadable）。
    記録のフォルダーがほかの ID と重なれば FolderOverlap（何も書かない）。
    """
    from . import fields as fields_mod
    from . import settings as settings_mod

    got = load_ids()
    if got.broken:
        raise _unreadable(ids_path(), IdsShape("broken"))
    _with_first(got, first_name)
    ident = Ident(new_id(got), name.strip())
    target = Path(folder).expanduser() if folder else default_folder(ident.id)
    check_folder(got, target)
    ident.folder = _home_form(target)
    target.mkdir(parents=True, exist_ok=True)
    home = base_dir() / IDS_DIR / ident.id
    home.mkdir(parents=True, mode=0o700, exist_ok=True)
    fl = fields_mod.Fields()
    fl.add(target.name or ident.id, ident.folder)
    fl.use(fl.fields[0].name)
    fields_mod.save_fields(fl, home / FIELDS_FILE)
    # seed.toml（送り先）と credentials.toml（token は新しい乱数）。前の ID の秘密は写さない。
    # 一覧に入るのはこの後なので、その間は外した ID と見なさない（removed_place）
    _ADDING.add(ident.id)
    try:
        settings_mod.load(target, credentials=home / CREDENTIALS_FILE)
    finally:
        _ADDING.discard(ident.id)

    def put(fresh: Ids):
        _with_first(fresh, first_name)
        if fresh.get(ident.id) is not None:  # ほかの過程が同じ番号を足した（まず起きない）
            raise IdsUnreadable(f"{ids_path()} に同じ番号がもう在ります。もう一度してください")
        check_folder(fresh, target)
        fresh.items.append(ident)
        fresh.current = ident.id
        return ident, None

    return _change(put)


def use(ident: str) -> Ident:
    """今の ID を替えて書く。一覧に無い番号は KeyError。current の行だけを替える（注釈と知らない鍵を残す。検-122）。"""
    from . import fields as fields_mod

    def put(got: Ids):
        it = got.get(ident)
        if it is None:
            raise KeyError(ident)
        got.current = ident
        text = fields_mod._with_current(got.seen, ident) if got.seen not in (None, _MISSING) else None
        return it, text

    return _change(put)


def remove(ident: str) -> None:
    """この端末から外す: その ID の credentials.toml を消し、一覧から外す。記録のフォルダーは消さない。

    秘密を先に消す（消せなければ OSError で、一覧はそのまま。一覧から消えて秘密だけ残る事をしない。検-123 の 2）。
    初めの ID は外せない（ValueError）。今の ID を外したら、今は初めの ID に戻る。
    """
    got = load_ids()
    if got.broken:
        raise _unreadable(ids_path(), IdsShape("broken"))
    if got.get(ident) is None:
        raise KeyError(ident)
    if got.is_first(ident):
        raise ValueError("初めの ID は外せない")
    (dir_of(got, ident) / CREDENTIALS_FILE).unlink(missing_ok=True)
    try:  # 送ってよいかの答えも消す（秘密ではないので、消せなくても一覧から外す）
        (dir_of(got, ident) / CONSENT_FILE).unlink(missing_ok=True)
    except OSError:
        pass

    def put(fresh: Ids):
        it = fresh.get(ident)
        if it is None:
            raise KeyError(ident)
        fresh.items.remove(it)
        if fresh.current == ident:
            fresh.current = fresh.first.id if fresh.first else ""
        return None, None

    _change(put)
