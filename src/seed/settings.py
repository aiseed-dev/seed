# SPDX-License-Identifier: AGPL-3.0-or-later
"""設定 seed.toml（docs/記録の形.md §7）と秘密 credentials.toml の読み書き。

seed.toml の置き場所は記録のフォルダーの中（既定は ~/seed/seed.toml）。無ければ作り、language を決める。
秘密（token、invite、draw_token、anthropic_key、meta_key）は記録のフォルダーに置かない（設計書 §5.1）。
~/.config/seed/credentials.toml（許可 600。SEED_CREDENTIALS で場所を変えられる）に分ける。
seed.toml に古い token / invite があれば credentials へ移して seed.toml から消し、標準エラーに一行知らせる。
書くのは tomllib が読める素の形だけ（値は文字だけなので、依存を足さずに自分で書く）。
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sys
import tomllib
from dataclasses import dataclass, fields
from dataclasses import field as _field  # 欄の名 field（今の畑）と重ならないように
from pathlib import Path

from . import lang
from .records import Folder

DEFAULT_FOLDER = "~/seed"
DEFAULT_SERVER = "https://seed.aiseed.dev"
PLACE_LEVELS = ("prefecture", "city", "oaza")
KEEP_LEVELS = ("text", "photos", "research")  # keep.LEVELS と同じ（keep.py は records に依る）
FILENAME = "seed.toml"
ENV_FOLDER = "SEED_FOLDER"  # テストや別の畑用に、既定のフォルダーを変える
ENV_SERVER = "SEED_SERVER_URL"
# 話すの Claude Code に渡す、始めた時のサーバー。送る命令はこの外へ送らない（検-022）
ENV_TALK_SERVER = "SEED_TALK_SERVER"
# 同じく、始めた時の描く機械（seed grow --draw。--server の無い時に解ける値、無ければ空）
ENV_TALK_DRAW = "SEED_TALK_DRAW"
# 同じく、始めた時の根（プロジェクトのフォルダーを解いた道）。命令の道はこの外を指さない（検-055）
ENV_TALK_ROOT = "SEED_TALK_ROOT"
ENV_CREDENTIALS = "SEED_CREDENTIALS"  # 秘密の置き場を変える（テストや別の人）
DEFAULT_CREDENTIALS = "~/.config/seed/credentials.toml"
CREDENTIALS_FILENAME = "credentials.toml"
SECRETS = (
    "token",
    "invite",
    "invite_url",
    "home_invite",
    "draw_token",
    "anthropic_key",
    "meta_key",
)  # seed.toml に書かない欄
DEFAULT_CLAUDE_MODEL = "claude-opus-5-5"  # 自分の鍵で呼ぶ時の既定（サーバーの読みと同じ）
ROUTES = ("local", "key", "server")  # Claude を呼ぶ所: 手元の Claude Code、自分の鍵、サーバー

COMMENTS = {
    "language": "本人の言葉の言語。無ければ OS の言語",
    "place_level": " / ".join(PLACE_LEVELS),
    "keep": " / ".join(KEEP_LEVELS) + "。どれだけ残すか（seed keep で変える）",
    "read": "local / key / server。アプリで Claude を呼ぶ所（読み取りと話す）。空なら手元の Claude、自分の鍵、サーバーの順",
    "claude_model": "自分の鍵で呼ぶモデル。空なら claude-opus-5-5。費用は本人に掛かる（claude-sonnet-5-5、claude-haiku-5-5 は安い）",
    "field": "今の畑（fields/ の下のフォルダーの名）。空ならプロジェクト全体（seed field use で変える）",
    "setup": "later なら、アプリを開いた時に準備の画面を出さない（歯車の「準備を見直す」からは開ける）",
    "home_url": "家の PC（seed home）の URL。写真の読みと話すと動画はここへ送る（スマートフォンの歯車の「PC を探す」で入る）",
    "home_start": "auto なら、PC のアプリを開いた時に、スマートフォンから写真を受ける seed home を始める（歯車で選ぶ）",
    "bulk": "重い物（写真の元 originals/）を置く別の盤の道。空なら記録のフォルダーの中（seed keep --bulk で変える）",
}

CREDENTIAL_COMMENTS = {
    "token": "触らない。公開の書き直しと取り下げに使う",
    "invite": "招待コード（Discord で渡す）。サーバーで読む・公開・一言に要る",
    "invite_url": "invite がどのサーバーの物か。違うサーバーへは invite を送らない（検-093）",
    "home_invite": "家の PC（home_url）の 6 桁の招待コード。home_url の PC へだけ送る",
    "draw_token": "seed grow --draw の描く機械（halo の門）の token。Authorization: Bearer で送る",
    "anthropic_key": "自分の Claude の鍵（Anthropic の API の鍵）。アプリが Anthropic の API に直に送るだけ",
    "meta_key": "Meta の Model API の鍵。写真の覆い％（SAM 3.1）と声の書き取り（Muse Voice Transcribe）だけに使う",
}


@dataclass
class Settings:
    folder: str = DEFAULT_FOLDER
    server_url: str = DEFAULT_SERVER  # 外のサーバー（公開、一言、照会、同定。家の PC が無ければ読みと話すも）
    home_url: str = ""  # 家の PC（seed home。設計書 §5.34 の 2）。在れば写真の読みと話すと動画はここへ
    name: str = ""
    language: str = ""
    place_level: str = "city"
    keep: str = "photos"
    bulk: str = ""
    field: str = ""  # 今の畑（設計書 §5.12）。fields/ が無いプロジェクトでは使わない
    read: str = ""  # Claude を呼ぶ所（local / key / server）。空なら在る物を ROUTES の順に
    claude_model: str = ""  # 自分の鍵で呼ぶモデル。空なら DEFAULT_CLAUDE_MODEL
    setup: str = ""  # 準備の画面（設計書 §5.19）。"later" は「今はしない」を押した。空なら足りない時に出す
    home_start: str = (
        ""  # "auto" は PC のアプリを開いた時に seed home を子として始める（設計書 §5.19）。空なら始めない
    )
    token: str = ""
    invite: str = ""  # 下の property（invite_for）。組の URL のサーバーへだけ渡す
    invite_url: str = (
        ""  # invite がどのサーバーの物か（入れた時の相手）。空は古い形で、server_url の物とみなす
    )
    home_invite: str = _field(default="", repr=False)  # 家の PC の招待コード。home_url へだけ送る
    draw_token: str = ""
    anthropic_key: str = _field(default="", repr=False)  # 値を repr（例外の文、ログ）に出さない
    meta_key: str = _field(default="", repr=False)  # SAM 3.1 と声の書き取り（meta.py）
    extra: dict = _field(default_factory=dict)  # 知らない鍵。消さずに書き戻す
    path: Path | None = _field(default=None, compare=False)
    override_url: str | None = _field(default=None, compare=False)  # この回だけのサーバー。書かない
    credentials: Path | None = _field(default=None, compare=False)  # 秘密の置き場
    cred_extra: dict = _field(default_factory=dict, compare=False)  # credentials の知らない鍵
    # credentials に別の値があって移せなかった秘密。seed.toml に残して書き戻す（消すと失う）
    kept_inline: set = _field(default_factory=set, compare=False)
    # この回だけの畑（--field、畑のフォルダーを指す --folder）。書かない
    pick: str | None = _field(default=None, compare=False)

    @property
    def project(self) -> Path:
        """プロジェクトフォルダー（seed.toml の在る所）。"""
        return Path(self.folder).expanduser()

    @property
    def field_names(self) -> list[str]:
        """プロジェクトの畑（fields/ の下のフォルダー）の名、名の順。fields/ が無いか空なら []。"""
        return field_names(self.project)

    @property
    def current_field(self) -> str | None:
        """選んでいる畑の名。畑が一つ（fields/ が無い）か、プロジェクト全体なら None。"""
        name = self.pick if self.pick is not None else self.field
        return name if name and name in self.field_names else None

    @property
    def whole(self) -> bool:
        """畑が幾つもあるプロジェクトの全体を見ている。"""
        return bool(self.field_names) and self.current_field is None

    @property
    def records(self) -> Folder:
        bulk = Path(self.bulk).expanduser() if self.bulk else None
        name = self.current_field
        if name is not None:
            return self.field_folder(name)
        return Folder(self.project, bulk=bulk, whole=self.whole)

    def field_folder(self, name: str) -> Folder:
        """プロジェクトの畑一つの Folder（全体の時に畑ごとに見る）。"""
        bulk = Path(self.bulk).expanduser() if self.bulk else None
        return Folder(
            self.project / FIELDS_DIR / name,
            bulk=bulk / FIELDS_DIR / name if bulk else None,
            project=self.project,
        )

    @property
    def model(self) -> str:
        """自分の鍵で呼ぶモデル。"""
        return self.claude_model.strip() or DEFAULT_CLAUDE_MODEL

    @property
    def server(self) -> str:
        """呼ぶサーバー。override_url → 環境変数 SEED_SERVER_URL → server_url。前の二つはファイルに書かない。"""
        return (self.override_url or os.environ.get(ENV_SERVER) or self.server_url).rstrip("/")

    @property
    def to_home(self) -> bool:
        """写真の読みと話すと動画を家の PC（home_url）へ送るか。この回だけのサーバー（--server-url、
        SEED_SERVER_URL）を渡した時は、そちらを使う。"""
        return bool(self.home_url.strip()) and not (self.override_url or os.environ.get(ENV_SERVER))

    @property
    def reader(self) -> str:
        """写真の読みと話すと動画の送り先。家の PC が決まっていればそれ、無ければ外のサーバー（設計書 §5.34 の 2）。"""
        return self.home_url.strip().rstrip("/") if self.to_home else self.server

    @property
    def reader_invite(self) -> str:
        """reader へ送ってよい招待コード。家の PC には home_invite、外のサーバーには invite（違う相手へ送らない。検-093）。"""
        return self.home_invite if self.to_home else self.invite

    def set_home(self, url: str) -> None:
        """家の PC の URL を置く。前と違う PC なら、前の PC の招待コードは消す（新しい相手へ送らない。検-093）。

        外のサーバー（server_url、invite、invite_url）と読む所（read）には触らない（設計書 §5.34 の 2）。
        """
        url = url.strip().rstrip("/")
        if url != self.home_url.strip().rstrip("/"):
            self.home_invite = ""
        self.home_url = url

    def invite_for(self, server: str) -> str:
        """server へ送ってよい招待コード（token）。組の URL と違えば空（--server-url、SEED_SERVER_URL、URL を
        替えた後に、前の相手の token を送らない。検-093）。組が無い古い形は server_url の物とみなす。"""
        raw = self.__dict__.get("_invite", "")
        bound = (self.invite_url or self.server_url).rstrip("/")
        return raw if raw and server.rstrip("/") == bound else ""

    def _raw(self, name: str):
        """書く値（invite は組を見ない元の値）。"""
        return self.__dict__.get("_invite", "") if name == "invite" else getattr(self, name)

    def render(self) -> str:
        """seed.toml の文。秘密は書かない（移せなかった物だけ残す）。"""
        out = []
        for f in fields(self):
            if f.name in NOT_WRITTEN:
                continue
            if f.name in SECRETS and f.name not in self.kept_inline:
                continue
            if f.name == "field" and not self.field:  # 畑が一つのプロジェクトには書かない
                continue
            if f.name == "setup" and not self.setup:  # 「今はしない」を押すまでは書かない
                continue
            if f.name == "home_start" and not self.home_start:  # 選ぶまでは書かない
                continue
            if f.name == "home_url" and not self.home_url:  # 家の PC を見つけるまでは書かない
                continue
            line = f"{f.name} = {_toml_str(self._raw(f.name))}"
            if f.name in COMMENTS:
                line = f"{line:<30} # {COMMENTS[f.name]}"
            out.append(line)
        out += [f"{k} = {_toml_value(v)}" for k, v in self.extra.items() if not isinstance(v, dict)]
        for k, v in self.extra.items():  # 表（例 [grow] server）は最後に、表のまま書き戻す
            if isinstance(v, dict):
                out += ["", f"[{k}]"] + [f"{kk} = {_toml_value(vv)}" for kk, vv in v.items()]
        return "\n".join(out) + "\n"

    def render_credentials(self) -> str:
        out = ["# seed の秘密（設計書 §5.1）。人に見せない、写さない、記録のフォルダーに置かない"]
        for k in SECRETS:
            if k in self.kept_inline:
                continue
            line = f"{k} = {_toml_str(self._raw(k))}"
            out.append(f"{line:<40} # {CREDENTIAL_COMMENTS[k]}")
        out += [f"{k} = {_toml_value(v)}" for k, v in self.cred_extra.items() if not isinstance(v, dict)]
        return "\n".join(out) + "\n"

    def save(self, path: Path | None = None) -> Path:
        path = Path(path or self.path or settings_path(Path(self.folder)))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.render(), encoding="utf-8")
        self.path = path
        self.save_credentials()
        return path

    def save_credentials(self) -> Path:
        """credentials.toml を 600 で書く（中身が同じなら触らない。許可だけは直す）。

        一覧から外した ID の置き場には書かない（外した後も持っていた古い設定から、消した秘密をまた作らない。
        設計書 §5.28、検-123 の確かめ直し）。
        """
        cred = Path(self.credentials or credentials_path(None, Path(self.path).parent if self.path else None))
        from . import ids  # ids は settings を使う時だけ読む

        if ids.removed_place(cred):
            print(f"seed: {cred} は外した ID の置き場なので、書かない", file=sys.stderr)
            self.credentials = cred
            return cred
        text = self.render_credentials()
        old = None
        try:
            old = cred.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            pass
        if old != text:
            write_secret(cred, text)
        else:
            os.chmod(cred, 0o600)
        self.credentials = cred
        return cred

    def reload_secrets(self) -> None:
        """credentials.toml を読み直して、秘密と知らない鍵を置き直す（seed.toml に残した秘密は替えない）。

        網を待つ間に ID を替えた時、ほかの設定の物が同じ置き場に書いた後に、古いまま書き戻さないため（検-121）。
        読めない時は、持っている物のまま（空で置き直して、後で空を書かない）。
        """
        try:
            cred = tomllib.loads(Path(self.credentials or credentials_path()).read_text(encoding="utf-8"))
        except FileNotFoundError:
            cred = {}
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            return
        self.cred_extra = {k: v for k, v in cred.items() if k not in SECRETS}
        for k in SECRETS:
            if k in self.kept_inline:
                continue
            stored = str(cred.get(k) or "")
            if k == "invite":
                self.__dict__["_invite"] = stored  # 組は invite_url から（置き直して組を替えない）
            else:
                setattr(self, k, stored)

    @classmethod
    def parse(cls, text: str) -> Settings:
        data = tomllib.loads(text)
        known = {f.name for f in fields(cls)} - NOT_WRITTEN
        s = cls(**{k: str(v) for k, v in data.items() if k in known})
        s.extra = {k: v for k, v in data.items() if k not in known}
        return s


def _get_invite(self: Settings) -> str:
    """今のサーバー（Settings.server）へ送ってよい招待コード。組の URL と違えば空。"""
    return self.invite_for(self.server)


def _set_invite(self: Settings, value: str) -> None:
    """招待コードを置く。作り終えた後に置いた時は、今のサーバーと組にする（空なら組も空）。

    作る間（__init__、parse）は組を触らない（組は invite_url の欄から入る）。
    """
    self.__dict__["_invite"] = value
    if "pick" in self.__dict__:  # 欄の最後まで入った後（作り終えた後）
        self.invite_url = self.server if value else ""


Settings.invite = property(_get_invite, _set_invite)  # type: ignore[assignment]

NOT_WRITTEN = frozenset({"extra", "path", "override_url", "credentials", "cred_extra", "kept_inline", "pick"})
FIELDS_DIR = "fields"  # プロジェクトの中の畑の置き場（設計書 §5.12）


def field_names(project: Path | str) -> list[str]:
    """プロジェクトの畑の名（fields/ の下のフォルダー。. で始まる物は除く）。"""
    d = Path(project).expanduser() / FIELDS_DIR
    if not d.is_dir():
        return []
    return sorted(p.name for p in d.iterdir() if p.is_dir() and not p.name.startswith("."))


def read_field(project: Path | str) -> str:
    """seed.toml の field を読むだけ（作らない、秘密を読まない）。無いか読めなければ空。"""
    try:
        data = tomllib.loads(settings_path(project).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return ""
    return str(data.get("field") or "")


def write_field(project: Path | str, name: str) -> Settings:
    """seed.toml の field を name（空ならプロジェクト全体）にして書く。"""
    st = load(project)
    st.field = name
    st.save()
    return st


def move_home(st: Settings, keep: bool = True) -> None:
    """server_url が家の PC（seed home）だった古い形を直す（設計書 §5.34 の 2）。聞くのは呼ぶ側（網に出る）。

    keep なら、その URL と招待コードを home_url と home_invite に移す（家の PC がもう在れば、そちらを残す）。
    keep が偽（PC のアプリ。PC は家の PC へ送らない）なら移さない。どちらも server_url は既定に戻し、
    家の PC の招待コードを外のサーバーの欄から消す。外のサーバーの物と組になった招待コードは残す。
    """
    url = st.server_url.strip().rstrip("/")
    code = st.invite_for(url)
    if keep and not st.home_url.strip():
        st.home_url, st.home_invite = url, code
    st.server_url = DEFAULT_SERVER
    if code:
        st.invite = ""


def write_secret(path: Path, text: str) -> None:
    """秘密のファイルを、はじめから 600 で書く（置き換えで。親のフォルダーは 700 で作る）。"""
    path = Path(path)
    if not path.parent.exists():
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    # 一時のファイルの名は書くたびに違い、O_EXCL で新しく作る（ほかの人が先に置いた物や symlink を辿らない。検-032）
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            # umask に依らない。Windows の Python 3.11、3.12 には無い（検-044 の W-7）
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            os.write(fd, text.encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def credentials_path(given: Path | str | None = None, folder: Path | str | None = None) -> Path:
    """秘密の置き場。given → 環境変数 SEED_CREDENTIALS → ID の credentials.toml（設計書 §5.28。
    ids.toml が無いか初めの ID なら ~/.config/seed/credentials.toml）。

    folder（記録のフォルダー）を渡すと、その記録を持つ ID の置き場（どの ID の物でもなければ今の ID）。
    開いた記録と秘密を、ids.toml の今の ID でなく、記録から決める（家のサーバー、MCP、記録のフォルダーの中の命令。検-120）。
    """
    got = given or os.environ.get(ENV_CREDENTIALS)
    if got:
        return Path(got).expanduser()
    from . import ids  # ids は settings を使う時だけ読む

    if folder is not None:
        return ids.dir_for_folder(folder) / CREDENTIALS_FILENAME
    return ids.current_dir() / CREDENTIALS_FILENAME


def read_credentials(path: Path) -> dict:
    """credentials.toml を読む。無いか読めなければ空。"""
    try:
        return tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        print(f"seed: {path} を読めない（{type(e).__name__}）。秘密は空として扱う", file=sys.stderr)
        return {}


def _toml_str(v: str) -> str:
    # JSON の文字の書き方は TOML の basic string として読める。JSON は \x00〜\x1f を逃がすが、TOML が断る DEL（\x7f）は
    # そのまま書くので、\u007f に逃がす（書いた seed.toml や fields.toml が読めなくなる。検-054）
    return json.dumps(str(v), ensure_ascii=False).replace("\x7f", "\\u007f")


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    return _toml_str(v)


def default_folder() -> Path:
    """既定の記録のフォルダー。SEED_FOLDER → 足した ID の記録のフォルダー（設計書 §5.28）→ ~/seed。"""
    return Path(_folder_text()).expanduser()


def _folder_text() -> str:
    """既定のフォルダーを seed.toml に書く形で。~/seed はそのまま ~/seed と書く。"""
    if os.environ.get(ENV_FOLDER):
        return os.environ[ENV_FOLDER]
    from . import ids

    got = ids.current_folder()
    return str(got) if got is not None else DEFAULT_FOLDER


def settings_path(folder: Path | str | None = None) -> Path:
    return Path(folder or default_folder()).expanduser() / FILENAME


def load(
    folder: Path | str | None = None, create: bool = True, credentials: Path | str | None = None
) -> Settings:
    """設定を読む。無ければ（create なら）作って書く。足りない token と language は足して書き戻す。

    folder を渡すと、そのフォルダーの seed.toml を使い、folder もそこにする。
    秘密は credentials（渡された置き場）か credentials_path()（このフォルダーを持つ ID の置き場）から読む。
    seed.toml に古い token / invite / draw_token があれば credentials へ移し、seed.toml から消す。
    """
    path = settings_path(folder)
    if path.exists():
        s = Settings.parse(path.read_text(encoding="utf-8"))
        s.path = path
        if folder is not None:
            s.folder = str(Path(folder).expanduser())
    else:
        # 新しく作るときは seed.toml を置くフォルダーが記録のフォルダー
        s = Settings(folder=str(Path(folder).expanduser()) if folder else _folder_text(), path=path)
    changed = not path.exists()
    s.credentials = credentials_path(credentials, path.parent)  # 記録を持つ ID の秘密（検-120）
    cred = read_credentials(s.credentials)
    s.cred_extra = {k: v for k, v in cred.items() if k not in SECRETS}
    moved, kept = [], []
    for k in SECRETS:
        inline = s._raw(k)  # seed.toml に書かれていた値（古い形）
        stored = str(cred.get(k) or "")
        if inline and stored and inline != stored:
            kept.append(k)  # 両方に違う値。消すと失うので seed.toml に残す
            s.kept_inline.add(k)
        elif inline:
            moved.append(k)
        elif k == "invite":
            s.__dict__["_invite"] = stored  # 組は下の invite_url から（置き直して組を替えない）
        else:
            setattr(s, k, stored)
    if moved:
        changed = True
        if create:
            print(
                f"seed: {', '.join(moved)} を {path} から {s.credentials} に移した（秘密は記録のフォルダーに置かない）",
                file=sys.stderr,
            )
    if kept:
        print(
            f"seed: {', '.join(kept)} が {path} と {s.credentials} で違うので移さなかった。"
            f"このフォルダー用に {ENV_CREDENTIALS} で別の置き場を指すと移せる",
            file=sys.stderr,
        )
    raw_invite = s.__dict__.get("_invite", "")
    bound_old = bool(raw_invite) and not s.invite_url and "invite" not in s.kept_inline
    if bound_old:
        # 古い形（組の URL の欄が無い）: その時の server_url と組にして、一度だけ書き戻す（検-093）
        s.invite_url, changed = s.server_url.rstrip("/"), True
    if not s.token:
        s.token, changed = secrets.token_urlsafe(24), True
    if not s.language:
        s.language, changed = lang.default_language(None), True
    if s.place_level not in PLACE_LEVELS:
        s.place_level, changed = "city", True
    if s.keep not in KEEP_LEVELS:
        s.keep, changed = "photos", True
    if not s.credentials.exists():
        changed = True
    if changed and create:
        s.save(path)
    elif bound_old and s.credentials.exists() and "invite" in cred:
        # 作らない読み方（seed home、seed mcp）でも、在る置き場は一度だけ新しい形に（ほかの欄は変えない）
        add_invite_url(s.credentials, s.invite_url)
    return s


def add_invite_url(path: Path, url: str) -> None:
    """在る credentials.toml の頭に invite_url の一行だけを足す（ほかの行はそのまま。600 で置き換え）。

    頭に足すのは、表（[...]）の後ろに書くとその表の欄になるため。足した後に読めなければ書かない。
    """
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return
    line = f"invite_url = {_toml_str(url)}{' ' * 10}# {CREDENTIAL_COMMENTS['invite_url']}"
    # 空の invite_url の行が在れば、その行を替える（二つ書くと読めなくなる）
    new, n = re.subn(r"(?m)^invite_url\s*=.*$", lambda m: line, text, count=1)
    if not n:
        new = f"{line}\n{text}"
    try:
        tomllib.loads(new)
    except tomllib.TOMLDecodeError:
        return
    write_secret(Path(path), new)
