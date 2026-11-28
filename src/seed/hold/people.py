# SPDX-License-Identifier: AGPL-3.0-or-later
"""預かりの人の台帳と、一人に一つのフォルダー（設計書 §5.27 の 9、20、21、23、29）。

- 人の id はサーバーが乱数で作る（[a-z0-9] 16 字。records.ID_RE に合う）。呼び名は人が読むための飾りで、
  道にも見分けにも使わない。同じ呼び名が幾つ在っても別の人。消した id は使い回さない。
- 台帳は root/people.json（600。錠を掛け、一時のファイルを経て置き換えで書く）。
  {"people": {"<id>": {"state": "open" | "suspended" | "closed" | "deleted", ...}}}。
  open は呼び名と作った日時、suspended は止めた日時も、closed は閉じた日時も、
  deleted は「消した」印と日だけ（中身は残さない）。
- 止める（suspended。§5.27 の 12）は、預かりの管理が口座を一時止める状態。止めている間は folder も token も
  パスキーも断り、unsuspend で戻る。閉じた（closed。消している途中）とは別で、resume_deletions は触らない。
- 人のフォルダーを返すのは People.folder だけ（§5.27 の 20）。道は root/people/<id> の決め打ち。
  根を作るのは create だけで、根が無い人には folder が断る（§5.27 の 21）。
- 消す順（§5.27 の 29）: (a) 閉じた印 → (b) token とパスキーの行を台帳から外す → (c) 呼ぶ側が渡した wait で、
  走っている受けを待つ → (d) フォルダーを消す → (e) 消した印と日だけを残す。途中で止まっても (a) が先なので入られない。
  起きた時に resume_deletions が、閉じた印の人を続きから消す。
- この台帳を読む所（is_open、folder）は錠を取らない。中で token とパスキーの錠を取る所と重ならない様に。
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import secrets
import shutil
import stat
import string
import threading
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path

from .. import records as R
from ..server import passkey as PK
from . import locked, write_json
from .settings import HoldSettings

ID_LEN = 16
ID_CHARS = string.ascii_lowercase + string.digits
PERSON_RE = re.compile(rf"^[a-z0-9]{{{ID_LEN}}}\Z")  # records.ID_RE の内に入る形
NICK_MAX = 64  # 呼び名の字の上限（飾りなので短く）
OPEN, SUSPENDED, CLOSED, DELETED = "open", "suspended", "closed", "deleted"
STATES = (OPEN, SUSPENDED, CLOSED, DELETED)
# can_store の断る理由
FULL_DISK = "disk"  # 盤の空きが下限を切る（全部の人を断る）
FULL_QUOTA = "quota"
USAGE_WALK = 600.0  # 覚えた量を、歩き直して合わせる間（秒）  # その人の置ける量を超える


class PeopleError(Exception):
    """人の台帳を読めない、形が違う。"""


class NoFolder(Exception):
    """その人のフォルダーを渡せない。reason は短い語。

    form（id の形が違う）| unknown（台帳に無い）| suspended（止めている）| closed（閉じた。消している途中）|
    deleted（消した）|
    missing（根が無い）| outside（道が root/people/<id> の外を指す。link など）
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def new_id(taken=()) -> str:
    """新しい人の id。[a-z0-9] 16 字（約 82 bit）。taken（台帳の全部の id。消した物も）と重ならない。"""
    taken = set(taken)
    while True:
        pid = "".join(secrets.choice(ID_CHARS) for _ in range(ID_LEN))
        if pid not in taken:
            return pid


def id_ok(pid) -> bool:
    """人の id の形か（PERSON_RE と records.ID_RE の両方に合う）。"""
    return isinstance(pid, str) and bool(PERSON_RE.match(pid)) and bool(R.ID_RE.match(pid))


def _fsync_dir(d: Path) -> None:
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def _clean_nick(nick) -> str:
    nick = nick.strip() if isinstance(nick, str) else ""
    if not nick or len(nick) > NICK_MAX:
        raise ValueError(f"呼び名は 1〜{NICK_MAX} 字")
    if any(unicodedata.category(c).startswith("C") for c in nick):
        raise ValueError("呼び名に制御の字は入れない")
    return nick


def _parse(text: str) -> dict[str, dict]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise PeopleError("人の台帳が JSON として読めない") from None
    people = data.get("people") if isinstance(data, dict) else None
    if not isinstance(people, dict):
        raise PeopleError('人の台帳は {"people": {...}} の形で書く')
    for pid, e in people.items():
        if not id_ok(pid) or not isinstance(e, dict) or e.get("state") not in STATES:
            raise PeopleError("人の台帳の一件の形が違う")
        if e["state"] != DELETED and not isinstance(e.get("nick"), str):
            raise PeopleError("人の台帳の一件に呼び名が無い")
    return people


class People:
    """人の台帳と、人のフォルダー。

    disk_free は盤の空きのバイトを返す関数（テストで差し替える）。無ければ root の盤の空き。
    """

    def __init__(self, settings: HoldSettings, disk_free: Callable[[], int] | None = None) -> None:
        self.settings = settings
        self.path = settings.people_file
        self.disk_free = disk_free or (lambda: shutil.disk_usage(settings.root).free)
        self._people: dict[str, dict] = {}
        self._stamp: tuple[int, int, int] | None = None
        self._lock = threading.Lock()
        self._usage: dict[str, tuple[int, float]] = {}  # 人の id → （量、歩いた時）

    # ---- 台帳

    def _read(self) -> dict[str, dict]:
        """台帳を読む（錠の中で、書き直す前に）。無ければ空。"""
        try:
            text = self.path.read_text("utf-8")
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeDecodeError) as e:
            raise PeopleError(f"人の台帳を読めない ({type(e).__name__})") from None
        return _parse(text)

    def _write(self, people: dict[str, dict]) -> None:
        write_json(self.path, {"people": people})

    def _entries(self) -> dict[str, dict]:
        """読む側。ファイルが変われば読み直す。読めなければ PeopleError（前の物で通さない。閉じた印を見落とさない）。"""
        try:
            st = self.path.stat()
            stamp: tuple[int, int, int] | None = (st.st_mtime_ns, st.st_size, st.st_ino)
        except FileNotFoundError:
            stamp = None
        except OSError as e:
            raise PeopleError(f"人の台帳を読めない ({type(e).__name__})") from None
        with self._lock:
            if stamp is None:
                self._people, self._stamp = {}, None
            elif stamp != self._stamp:
                self._people = self._read()
                self._stamp = stamp
            return self._people

    def get(self, pid: str) -> dict | None:
        """台帳のその人の一件の写し（消した人は「消した」印と日だけ）。無ければ None。"""
        e = self._entries().get(pid) if id_ok(pid) else None
        return dict(e) if e is not None else None

    def is_open(self, pid: str) -> bool:
        """台帳に在り、閉じても消してもいない人か。門（token、パスキー）はこれで見る。"""
        e = self._entries().get(pid) if id_ok(pid) else None
        return e is not None and e["state"] == OPEN

    def nick(self, pid: str) -> str | None:
        """呼び名（飾り）。開いている人だけ。"""
        e = self._entries().get(pid) if id_ok(pid) else None
        return e["nick"] if e is not None and e["state"] == OPEN else None

    def create(self, nick: str) -> str:
        """新しい人。新しい id を作り、root/people/<id>/ を 700 で作る。id を返す。

        呼び名は飾りなので、同じ呼び名の人が在っても別の人になる。根を作るのはここだけ（§5.27 の 21）。
        """
        nick = _clean_nick(nick)
        self.settings.make_dirs()
        with locked(self.path):
            people = self._read()
            pid = new_id(people.keys())
            place = self.settings.people_dir / pid
            place.mkdir(mode=0o700)  # 在れば FileExistsError（新しい id のフォルダーが既に在るのはおかしい）
            os.chmod(place, 0o700)
            _fsync_dir(self.settings.people_dir)  # 新しい項を親に書き切る（検-098 の 9）
            people[pid] = {"state": OPEN, "nick": nick, "created": _now()}
            try:
                self._write(people)
            except BaseException:
                place.rmdir()
                raise
        return pid

    # ---- 人 → フォルダー（§5.27 の 20。ほかの所は道を組まない）

    def folder(self, pid: str) -> Path:
        """その人のフォルダー（root/people/<id>）。渡せなければ NoFolder。

        id の形、台帳に在る事、開いている事、根が在る事、道を辿った先が root/people の直下の
        その id のフォルダーである事（people/ も <id>/ も link でない）を見る。根は作らない。
        """
        if not id_ok(pid):
            raise NoFolder("form")
        e = self._entries().get(pid)
        if e is None:
            raise NoFolder("unknown")
        if e["state"] != OPEN:
            raise NoFolder(e["state"])
        place = self.settings.people_dir / pid
        try:
            real = place.resolve(strict=True)
            base = self.settings.root.resolve(strict=True) / "people"
        except OSError:  # 無い、壊れた link、辿れない
            raise NoFolder("missing") from None
        if real != base / pid:
            raise NoFolder("outside")
        if not real.is_dir():
            raise NoFolder("missing")
        return place

    def passkey(self, book: PK.PasskeyBook, cred_id: str) -> tuple[dict | None, str]:
        """入る時のパスキーの一件を、人が開いている時だけ渡す。（一件、""）か（None、理由）。

        理由は unknown | revoked（パスキーの行）か suspended（止めている人）か
        closed（人の id が無い行、閉じた・消した人）。
        消す順の (a) の後、(b) でパスキーを外す前でも、ここで断る（§5.27 の 29）。
        """
        entry, why = book.find(cred_id)
        if entry is None:
            return None, why
        pid = entry.get("person")
        if not isinstance(pid, str) or not self.is_open(pid):
            e = self._entries().get(pid) if id_ok(pid) else None
            return None, SUSPENDED if e is not None and e["state"] == SUSPENDED else "closed"
        return entry, ""

    # ---- 止める（§5.27 の 12）

    def suspend(self, pid: str) -> None:
        """口座を止める。止めている間は folder（NoFolder "suspended"）、token、パスキーが断る。中身は消さない。

        もう止めている人には何もしない。台帳に無い・閉じた・消した人は NoFolder。
        """
        self._move(pid, OPEN, SUSPENDED, "suspended")

    def unsuspend(self, pid: str) -> None:
        """止めた口座を戻す。もう開いている人には何もしない。台帳に無い・閉じた・消した人は NoFolder。"""
        self._move(pid, SUSPENDED, OPEN, "")

    def _move(self, pid: str, src: str, dst: str, stamp: str) -> None:
        if not id_ok(pid):
            raise NoFolder("form")
        with locked(self.path):
            people = self._read()
            e = people.get(pid)
            if e is None:
                raise NoFolder("unknown")
            if e["state"] == dst:
                return
            if e["state"] != src:
                raise NoFolder(e["state"])
            e["state"] = dst
            if stamp:
                e[stamp] = _now()
            else:
                e.pop("suspended", None)
            self._write(people)

    # ---- 置ける量（§5.27 の 23）

    def _walk(self, place: Path) -> int:
        """dir の中の普通のファイルの大きさの合計。link は辿らず、数えない。"""
        total = 0
        stack = [str(place)]
        while stack:
            with os.scandir(stack.pop()) as it:
                for d in it:
                    st = d.stat(follow_symlinks=False)
                    if stat.S_ISDIR(st.st_mode):
                        stack.append(d.path)
                    elif stat.S_ISREG(st.st_mode):
                        total += st.st_size
        return total

    def usage(self, pid: str) -> int:
        """その人のフォルダーの中の普通のファイルの大きさの合計（バイト）。link は辿らず、数えない。

        歩いた値を覚え、受け口が置いた分を add_usage で足す。USAGE_WALK 秒ごとに歩き直して合わせる
        （写真が増えても、受けるたびに全部を歩かない。検-107 の 4）。
        """
        place = self.folder(pid)
        now = time.monotonic()
        with self._lock:
            got = self._usage.get(pid)
        if got is not None and now - got[1] < USAGE_WALK:
            return got[0]
        total = self._walk(place)
        with self._lock:
            self._usage[pid] = (total, now)
        return total

    def add_usage(self, pid: str, nbytes: int) -> None:
        """受け口が置いた分を、覚えた量に足す（覚えが無ければ何もしない。次に歩く）。"""
        with self._lock:
            got = self._usage.get(pid)
            if got is not None:
                self._usage[pid] = (got[0] + max(0, nbytes), got[1])

    def stored_bytes(self, pid: str) -> int | None:
        """状態に関わらず（止めた人も）、root/people/<id> の普通のファイルの合計。根が無い・link なら None。

        管理の命令の量を見る所だけが使う（中身は読まない。§5.27 の 12）。
        """
        if not id_ok(pid) or self.settings.people_dir.is_symlink():
            return None
        place = self.settings.people_dir / pid
        if place.is_symlink() or not place.is_dir():
            return None
        return self._walk(place)

    def can_store(self, pid: str, nbytes: int) -> str | None:
        """nbytes を足して置けるか。置けるなら None、断るなら理由（FULL_DISK か FULL_QUOTA）。

        盤の空きが下限を切るなら、どの人も断る（台帳と記録が書けなくなる前に止まる）。
        閉じた人、台帳に無い人は NoFolder（folder と同じ）。
        """
        if nbytes < 0:
            raise ValueError("nbytes は 0 以上")
        self.folder(pid)
        if self.disk_free() - nbytes < self.settings.disk_floor_bytes:
            return FULL_DISK
        if self.usage(pid) + nbytes > self.settings.quota_bytes:
            return FULL_QUOTA
        return None

    # ---- 消す順（§5.27 の 29）

    def delete_person(
        self,
        pid: str,
        tokens,
        passkey_path: Path | None,
        wait: Callable[[str], None] | None = None,
        forget: Callable[[str], None] | None = None,
    ) -> None:
        """その人を消す。(a) 閉じた印 → (b) token とパスキーの行を外す → (c) wait(pid) → (d) フォルダー → (e) 消した印。

        止めている人も消せる。tokens は tokens.HoldTokens（forget_person を使う）。passkey_path は預かりのパスキーのファイル。
        wait は呼ぶ側（預かりの口）が渡す、その人の走っている受けが済むまで待つ関数。
        受けは閉じた印の後は始まらない（folder が断る）ので、待つのは (a) より前に始まった物だけ。
        台帳に無い人、もう消した人は NoFolder。閉じた人（途中で止まった人）は続きから消す。
        forget は (b) で呼ばれる、ほかの台帳（登録用のコード、客、途中の動画）からその人を外す関数（検-105）。
        記録（SEED_AUDIT）の一行は呼ぶ側が書く。
        """
        self._close(pid)
        self._finish(pid, tokens, passkey_path, wait, forget)

    def resume_deletions(
        self, tokens, passkey_path: Path | None, forget: Callable[[str], None] | None = None
    ) -> list[str]:
        """起きた時に、閉じた印の人を続きから消す（フォルダーが残っていても、もう消えていても）。消した id の並び。

        起きた時は走っている受けが無いので待たない。
        """
        done = []
        for pid, e in sorted(self._entries().items()):
            if e["state"] == CLOSED:
                self._finish(pid, tokens, passkey_path, None, forget)
                done.append(pid)
        return done

    def _close(self, pid: str) -> None:
        """(a) 台帳に閉じた印。ここから is_open も folder も断る。"""
        if not id_ok(pid):
            raise NoFolder("form")
        with locked(self.path):
            people = self._read()
            e = people.get(pid)
            if e is None:
                raise NoFolder("unknown")
            if e["state"] == DELETED:
                raise NoFolder("deleted")
            if e["state"] in (OPEN, SUSPENDED):
                e["state"] = CLOSED
                e["closed"] = _now()
                self._write(people)

    def _finish(self, pid: str, tokens, passkey_path: Path | None, wait, forget=None) -> None:
        # (b) token と作り直し用の token、パスキーの行を台帳から外す（取り消しの印でなく、行ごと。中身を残さない）。
        # 錠は一つずつ取る（重ねない）
        tokens.forget_person(pid)
        if passkey_path is not None:
            PK.forget(passkey_path, pid)
        if forget is not None:
            forget(pid)
        with self._lock:
            self._usage.pop(pid, None)
        # (c) 走っている受けを待つ
        if wait is not None:
            wait(pid)
        # (d) フォルダー
        self._remove_folder(pid)
        # (e) 消した印と日だけ
        with locked(self.path):
            people = self._read()
            if pid in people:
                people[pid] = {"state": DELETED, "deleted": dt.date.today().isoformat()}
                self._write(people)

    def _remove_folder(self, pid: str) -> None:
        """root/people/<id> を消す。people/ が link なら消さずに断る。<id> が link なら link だけを消す。"""
        if not id_ok(pid):
            raise NoFolder("form")
        if self.settings.people_dir.is_symlink():
            raise NoFolder("outside")
        place = self.settings.people_dir / pid
        if place.is_symlink():
            place.unlink()
        elif place.exists():
            shutil.rmtree(place)  # Linux では link を辿らない形で消す（shutil.rmtree.avoids_symlink_attacks）
