# SPDX-License-Identifier: AGPL-3.0-or-later
"""登録用のコード（設計書 §5.27 の 10）。新しい口座を作るだけで、今在る口座に鍵を足せない。

公開の seed の登録用のコード（gate.py の範囲 enroll。§5.22）と同じ考えで、台帳は預かりの root に一つ
（root/enrol.json、600。持つのはコードのハッシュだけ）。一件に、呼び名、作った日時、期限、使った日時、
その コードが作った人の id。

- コードを出すのは機械の上の人だけ（issue_enrol_code）。口は無い。
- 登録の問いを出す時に、そのコードの口座（人）を作る（パスキーの利用者の番号に人の id が要るので）。
  同じコードでもう一度問いを出すと、同じ口座を使う（途中でやめた人がやり直せる様に）。
  パスキーが登録できた時にコードを使った物にする。そこからはそのコードで何も出来ない。
- コードが作った口座の外には、どの口座にも鍵を足せない（渡す欄が無い）。二台目は本人の頁から（/me/passkeys）。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import secrets
import unicodedata
from pathlib import Path

from . import locked, write_json
from .settings import HoldSettings

FILE_NAME = "enrol.json"
DAYS = 7  # 既定の期限（公開の seed の登録用のコードと同じ）
MAX_DAYS = 90
NICK_MAX = 64  # people.NICK_MAX と同じ

# find の理由
UNKNOWN, EXPIRED, USED = "unknown", "expired", "used"


class EnrolError(Exception):
    """台帳を読めない、形が違う。コードの値は入れない。"""


def enrol_path(settings: HoldSettings) -> Path:
    """登録用のコードの台帳の道（root から決め打ち）。"""
    return settings.root / FILE_NAME


def code_hash(code: str) -> str:
    return hashlib.sha256(code.strip().encode("utf-8")).hexdigest()


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _iso(t: dt.datetime) -> str:
    return t.isoformat(timespec="seconds")


def _clean_nick(nick) -> str:
    nick = nick.strip() if isinstance(nick, str) else ""
    if not nick or len(nick) > NICK_MAX or any(unicodedata.category(c).startswith("C") for c in nick):
        raise ValueError(f"呼び名は 1〜{NICK_MAX} 字（制御の字は入れない）")
    return nick


def _read(path: Path) -> list[dict]:
    try:
        text = path.read_text("utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as e:
        raise EnrolError(f"登録用のコードの台帳を読めない ({type(e).__name__})") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise EnrolError("登録用のコードの台帳が JSON として読めない") from None
    rows = data.get("codes") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not all(
        isinstance(r, dict) and all(isinstance(r.get(f), str) for f in ("sha256", "nick", "expires"))
        for r in rows
    ):
        raise EnrolError('登録用のコードの台帳は {"codes": [...]} の形で書く')
    if any(f in r for r in rows for f in ("code", "token", "value")):
        raise EnrolError("登録用のコードの台帳にコードそのものの欄がある。置くのはハッシュだけ")
    return rows


def _write(path: Path, rows: list[dict]) -> None:
    """書く。期限を過ぎて口座を作らなかった行は落とす。"""
    now = _now()

    def stale(r: dict) -> bool:
        try:
            gone = dt.datetime.fromisoformat(r["expires"]) <= now
        except ValueError:
            gone = True
        return gone and not r.get("person")

    rows[:] = [r for r in rows if not stale(r)]
    write_json(path, {"codes": rows})


def forget_person(settings: HoldSettings, person: str) -> int:
    """その人の口座を作ったコードの行を外す（人を消す時。呼び名と人の id を残さない。検-105）。外した数。"""
    path = enrol_path(settings)
    if not person or not path.exists():
        return 0
    with locked(path):
        rows = _read(path)
        kept = [r for r in rows if r.get("person") != person]
        n = len(rows) - len(kept)
        if n:
            _write(path, kept)
    return n


def issue_enrol_code(settings: HoldSettings, nick: str, days: int = DAYS) -> str:
    """登録用のコードを一つ出して、生の値を返す（一度だけ）。台帳にはハッシュだけ。機械の上の人が使う。

    nick は新しい口座の呼び名（飾り）。days は期限の日数（1〜MAX_DAYS）。
    """
    nick = _clean_nick(nick)
    if not isinstance(days, int) or not 1 <= days <= MAX_DAYS:
        raise ValueError(f"期限は 1〜{MAX_DAYS} 日")
    path = enrol_path(settings)
    code = secrets.token_urlsafe(18)
    now = _now()
    with locked(path):
        rows = _read(path)
        rows.append(
            {
                "sha256": code_hash(code),
                "nick": nick,
                "created": _iso(now),
                "expires": _iso(now + dt.timedelta(days=days)),
                "used": "",
                "person": "",
            }
        )
        _write(path, rows)
    return code


class Enrolments:
    """登録用のコードの台帳を読む・使う側（口が使う）。"""

    def __init__(self, settings: HoldSettings) -> None:
        self.path = enrol_path(settings)

    def _match(self, rows: list[dict], sha: str) -> dict | None:
        for r in rows:
            if hmac.compare_digest(str(r["sha256"]), sha):
                return r
        return None

    def find(self, code: str) -> tuple[dict | None, str]:
        """（使える一件の写し、""）か（None、理由）。理由は unknown | expired | used。"""
        if not isinstance(code, str) or not code.strip() or len(code) > 256:
            return None, UNKNOWN
        r = self._match(_read(self.path), code_hash(code))
        if r is None:
            return None, UNKNOWN
        if r.get("used"):
            return None, USED
        try:
            expires = dt.datetime.fromisoformat(r["expires"])
        except ValueError:
            return None, EXPIRED
        if expires <= _now():
            return None, EXPIRED
        return dict(r), ""

    def bind_person(self, sha: str, person: str) -> str:
        """まだ口座の無いコードに人の id を結ぶ。結ばれていれば、その id を返す（呼ぶ側は作った人を消す）。

        使った・無いコードは EnrolError。
        """
        with locked(self.path):
            rows = _read(self.path)
            r = self._match(rows, sha)
            if r is None or r.get("used"):
                raise EnrolError("そのコードは使えない")
            if r.get("person"):
                return str(r["person"])
            r["person"] = person
            _write(self.path, rows)
        return person

    def mark_used(self, sha: str, person: str) -> bool:
        """コードを使った物にする。そのコードが person の口座を作った物で、まだ使っていない時だけ True。"""
        with locked(self.path):
            rows = _read(self.path)
            r = self._match(rows, sha)
            if r is None or r.get("used") or r.get("person") != person:
                return False
            r["used"] = _iso(_now())
            _write(self.path, rows)
        return True
