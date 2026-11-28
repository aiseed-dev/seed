# SPDX-License-Identifier: AGPL-3.0-or-later
"""預かりの token の台帳（設計書 §5.27 の 15、18）。

- 台帳は root/tokens.json（600）。持つのは token のハッシュだけ。token そのものは出した時に一度だけ返す。
- 種類は三つ。app（アプリ。受け口だけ）、connector（Claude の connector。/mcp だけ）、
  refresh（connector の作り直し用）。種類が違う token は check が断る。
- 行に、人の id、種類、範囲（read、write）、客の id、家族（同じ繋ぎの作り直しの並び）、家族の始まりの日時、
  作った日時、期限、取り消した日時、使った日時（作り直し用）、最後に使った日時。
- check は種類、期限、取り消し、人が開いている事（People.is_open）を見る。範囲（書く道具か）は呼ぶ側が見る。
- 作り直し用は使うたびに替える。使った物がもう一度来たら、その家族の token を全部取り消す。
  ただし替えた直後の GRACE 秒は、古い物に同じ新しい組を返す（台帳はハッシュだけなので、新しい組はメモリにだけ持つ）。
- 期限を過ぎた行は、書く時に台帳から落とす。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from . import locked, write_json
from .people import People, id_ok
from .settings import HoldSettings

APP, CONNECTOR, REFRESH = "app", "connector", "refresh"
KINDS = (APP, CONNECTOR, REFRESH)
SCOPES = ("read", "write")
DAY = 86400
APP_TTL = 30 * DAY  # アプリの token の命。公開の seed のパスキーの token（SEED_PASSKEY_DAYS の既定 30）と同じ
CONNECTOR_TTL = 3600  # connector の token の命（§5.27 の 18）
REFRESH_TTL = 30 * DAY  # 作り直し用の命（§5.27 の 18）
GRACE = 30.0  # 替えた直後に、古い作り直し用へ同じ新しい組を返す秒（§5.27 の 18）
TOUCH_EVERY = 60.0  # 最後に使った日時を書き直す間（呼ぶたびに台帳を書かない）
CLIENT_MAX = 256  # 客の id の長さの上限
KEY_RE = re.compile(r"^[0-9a-f]{8,64}\Z")  # 入った鍵の印（鍵の番号の sha256 の hex の頭）
RAW_FIELDS = ("token", "raw", "value", "code")  # 台帳に置かない欄


class TokenError(Exception):
    """台帳を読めない、形が違う、出せない。メッセージに token は入れない。"""


@dataclass(frozen=True)
class TokenInfo:
    id: str  # 台帳の行の id（token の値ではない）
    person: str
    kind: str
    scope: frozenset[str]
    client_id: str | None
    family: str | None
    created: int  # 秒（UNIX の時）
    expires_at: int  # 秒（UNIX の時）


def token_hash(raw: str) -> str:
    """token のハッシュ。token は 256 bit の乱数なので素の SHA-256 でよい。"""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def new_family() -> str:
    return secrets.token_hex(8)


def _iso(t: float) -> str:
    return dt.datetime.fromtimestamp(int(t), dt.UTC).isoformat(timespec="seconds")


def _epoch(s) -> float:
    try:
        return dt.datetime.fromisoformat(str(s)).timestamp()
    except ValueError:
        return 0.0


def _parse(text: str) -> list[dict]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise TokenError("token の台帳が JSON として読めない") from None
    rows = data.get("tokens") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise TokenError('token の台帳は {"tokens": [...]} の形で書く')
    for r in rows:
        if not all(isinstance(r.get(f), str) for f in ("id", "sha256", "person", "kind", "expires")):
            raise TokenError("token の台帳の一件の形が違う")
        if r["kind"] not in KINDS or not isinstance(r.get("scope"), list):
            raise TokenError("token の台帳の一件の種類か範囲が違う")
        if any(f in r for f in RAW_FIELDS):
            raise TokenError("token の台帳に token そのものの欄がある。置くのはハッシュだけ")
    return rows


def _info(r: dict) -> TokenInfo:
    return TokenInfo(
        id=r["id"],
        person=r["person"],
        kind=r["kind"],
        scope=frozenset(r["scope"]),
        client_id=r.get("client_id"),
        family=r.get("family"),
        created=int(_epoch(r.get("created"))),
        expires_at=int(_epoch(r["expires"])),
    )


class HoldTokens:
    """預かりの token の台帳。people は人の台帳（check と作り直しで、人が開いているかを見る）。

    clock は秒（UNIX の時）を返す関数（テストで差し替える）。
    """

    def __init__(
        self, settings: HoldSettings, people: People, clock: Callable[[], float] = time.time
    ) -> None:
        self.path = settings.tokens_file
        self.people = people
        self.clock = clock
        self._rows: list[dict] = []
        self._by_hash: dict[str, dict] = {}
        self._stamp: tuple[int, int, int] | None = None
        self._lock = threading.Lock()
        # 替えた古い作り直し用のハッシュ → (この時まで、新しい connector の token、新しい作り直し用)。メモリだけ
        self._grace: dict[str, tuple[float, str, str]] = {}

    # ---- 台帳

    def _read(self) -> list[dict]:
        try:
            text = self.path.read_text("utf-8")
        except FileNotFoundError:
            return []
        except (OSError, UnicodeDecodeError) as e:
            raise TokenError(f"token の台帳を読めない ({type(e).__name__})") from None
        return _parse(text)

    def _write(self, rows: list[dict], now: float) -> None:
        """期限を過ぎた行を落として書く。"""
        rows[:] = [r for r in rows if _epoch(r["expires"]) > now]
        write_json(self.path, {"tokens": rows})

    def _index(self) -> dict[str, dict]:
        """読む側。ファイルが変われば読み直す（ほかの process の取り消しも次の要求から効く）。"""
        try:
            st = self.path.stat()
            stamp: tuple[int, int, int] | None = (st.st_mtime_ns, st.st_size, st.st_ino)
        except FileNotFoundError:
            stamp = None
        except OSError as e:
            raise TokenError(f"token の台帳を読めない ({type(e).__name__})") from None
        with self._lock:
            if stamp is None:
                self._rows, self._by_hash, self._stamp = [], {}, None
            elif stamp != self._stamp:
                self._rows = self._read()
                self._by_hash = {r["sha256"]: r for r in self._rows}
                self._stamp = stamp
            return self._by_hash

    def _new_row(
        self,
        person: str,
        kind: str,
        scope: Iterable[str],
        ttl: float,
        client_id: str | None,
        family: str | None,
        since: str,
        now: float,
    ) -> tuple[str, dict]:
        raw = secrets.token_urlsafe(32)  # 256 bit
        row = {
            "id": secrets.token_hex(8),
            "sha256": token_hash(raw),
            "person": person,
            "kind": kind,
            "scope": sorted(set(scope)),
            "client_id": client_id,
            "family": family,
            "since": since,
            "created": _iso(now),
            "expires": _iso(now + ttl),
            "revoked": "",
            "last_used": "",
        }
        return raw, row

    def _usable(self, r: dict | None, kind: str, now: float) -> bool:
        return (
            r is not None
            and r["kind"] == kind
            and not r.get("revoked")
            and _epoch(r["expires"]) > now
            and self.people.is_open(r["person"])
        )

    # ---- 出す

    def issue(
        self,
        person: str,
        kind: str,
        scope: Iterable[str],
        ttl_seconds: float | None = None,
        client_id: str | None = None,
        family: str | None = None,
        key: str | None = None,
    ) -> str:
        """token を出して、生の値を返す（一度だけ）。台帳にはハッシュだけ。

        ttl_seconds が無ければ種類の既定（APP_TTL、CONNECTOR_TTL、REFRESH_TTL）。
        connector と refresh は client_id が要る。family が無ければ新しい家族にする。
        key は、入った時のパスキーの印（鍵の番号の sha256 の頭など。番号そのものは渡さない）。
        そのパスキーを外した時に revoke_key で、その鍵で出した token を切る（検-103）。
        開いていない人には出さない（TokenError）。
        """
        if key is not None and (not isinstance(key, str) or not KEY_RE.match(key)):
            raise TokenError("鍵の印の形が違う")
        if not id_ok(person) or not self.people.is_open(person):
            raise TokenError("その人には出せない")
        if kind not in KINDS:
            raise TokenError(f"種類は {', '.join(KINDS)}")
        scope = set(scope)
        if not scope <= set(SCOPES):
            raise TokenError(f"範囲は {', '.join(SCOPES)}")
        ttl = (
            float(ttl_seconds)
            if ttl_seconds is not None
            else {APP: APP_TTL, CONNECTOR: CONNECTOR_TTL}.get(kind, REFRESH_TTL)
        )
        if ttl <= 0:
            raise TokenError("命は 1 秒以上")
        if kind == APP:
            client_id = family = None
        else:
            if not isinstance(client_id, str) or not client_id or len(client_id) > CLIENT_MAX:
                raise TokenError("客の id が要る")
            family = family or new_family()
        now = self.clock()
        with locked(self.path):
            rows = self._read()
            since = next(
                (r.get("since", "") for r in rows if family and r.get("family") == family), ""
            ) or _iso(now)
            raw, row = self._new_row(person, kind, scope, ttl, client_id, family, since, now)
            if key is not None:
                row["key"] = key
            rows.append(row)
            self._write(rows, now)
        return raw

    def issue_connection(self, person: str, scope: Iterable[str], client_id: str) -> tuple[str, str]:
        """新しい繋ぎ（新しい家族）の connector の token と作り直し用の組。認可のコードと替える時に使う。"""
        family = new_family()
        access = self.issue(person, CONNECTOR, scope, client_id=client_id, family=family)
        refresh = self.issue(person, REFRESH, scope, client_id=client_id, family=family)
        return access, refresh

    # ---- 確かめる

    def check(self, raw: str, kind: str) -> TokenInfo | None:
        """token を確かめる。通れば TokenInfo、だめなら None。

        種類が違う、知らない、期限切れ、取り消した、人が閉じている・消した、は None。範囲は呼ぶ側が見る。
        作り直し用（refresh）は、使った物が GRACE 秒の外でもう一度来れば、その家族を全部取り消して None。
        GRACE 秒の内なら通す（use_refresh が同じ新しい組を返す）。
        通った時は最後に使った日時を付ける（TOUCH_EVERY 秒に一度だけ書く）。
        """
        if kind not in KINDS or not isinstance(raw, str) or not raw:
            return None
        h = token_hash(raw)
        r = self._index().get(h)
        now = self.clock()
        if not self._usable(r, kind, now):
            return None
        assert r is not None
        if kind == REFRESH and r.get("used"):
            if self._in_grace(h, now):
                return _info(r)
            self.revoke_family(r["family"])
            return None
        if now - _epoch(r.get("last_used")) >= TOUCH_EVERY:
            self._touch(r["id"], now)
        return _info(r)

    def _in_grace(self, h: str, now: float) -> bool:
        with self._lock:
            g = self._grace.get(h)
            return g is not None and now < g[0]

    def _touch(self, row_id: str, now: float) -> None:
        with locked(self.path):
            rows = self._read()
            for r in rows:
                if r["id"] == row_id:
                    r["last_used"] = _iso(now)
                    self._write(rows, now)
                    return

    # ---- 作り直し

    def use_refresh(self, raw: str, client_id: str | None = None) -> tuple[str, str] | None:
        """作り直し用を、新しい（connector の token、作り直し用）に替える。だめなら None。

        使った作り直し用は、もう使えない。使った物がもう一度来たら、その家族の token を全部取り消して None。
        ただし替えた直後の GRACE 秒は、同じ新しい組を返す（答えが途中で落ちた時と、同じ時に二つ来た時）。
        client_id を渡せば、出した客と同じ時だけ替える。
        """
        if not isinstance(raw, str) or not raw:
            return None
        h = token_hash(raw)
        now = self.clock()
        with locked(self.path):
            rows = self._read()
            r = next((x for x in rows if x["sha256"] == h), None)
            if not self._usable(r, REFRESH, now):
                return None
            assert r is not None
            if client_id is not None and r.get("client_id") != client_id:
                return None
            if r.get("used"):
                with self._lock:
                    self._sweep_grace(now)
                    g = self._grace.get(h)
                if g is not None:
                    new = next((x for x in rows if x["sha256"] == token_hash(g[2])), None)
                    if new is not None and not new.get("revoked"):
                        return g[1], g[2]
                    return None
                self._revoke_where(rows, lambda x: x.get("family") == r["family"], now)
                self._write(rows, now)
                return None
            r["used"] = r["last_used"] = _iso(now)
            same = (r["client_id"], r["family"], r.get("since", ""), now)
            access, a = self._new_row(r["person"], CONNECTOR, r["scope"], CONNECTOR_TTL, *same)
            refresh, b = self._new_row(r["person"], REFRESH, r["scope"], REFRESH_TTL, *same)
            rows += [a, b]
            self._write(rows, now)
            with self._lock:
                self._sweep_grace(now)
                self._grace[h] = (now + GRACE, access, refresh)
        return access, refresh

    def _sweep_grace(self, now: float) -> None:
        for k in [k for k, g in self._grace.items() if g[0] <= now]:
            del self._grace[k]

    # ---- 取り消す

    def _revoke_where(self, rows: list[dict], pred: Callable[[dict], bool], now: float) -> int:
        n = 0
        for x in rows:
            if pred(x) and not x.get("revoked"):
                x["revoked"] = _iso(now)
                n += 1
        return n

    def _revoke(self, pred: Callable[[dict], bool]) -> int:
        now = self.clock()
        with locked(self.path):
            rows = self._read()
            n = self._revoke_where(rows, pred, now)
            if n:
                self._write(rows, now)
        return n

    def revoke(self, row_id: str, person: str | None = None) -> int:
        """台帳の行の id の token を取り消す。person を渡せば、その人の行の時だけ。取り消した数（0 か 1）。"""
        return self._revoke(lambda x: x["id"] == row_id and (person is None or x["person"] == person))

    def revoke_family(self, family: str | None, person: str | None = None) -> int:
        """その家族（一つの繋ぎ）の token を全部取り消す。person を渡せば、その人の家族の時だけ。取り消した数。"""
        if not family:
            return 0
        return self._revoke(lambda x: x.get("family") == family and (person is None or x["person"] == person))

    def revoke_key(self, person: str, key: str) -> int:
        """その人の、その鍵の印で出した token を全部取り消す（パスキーを外した時）。取り消した数。"""
        if not key:
            return 0
        return self._revoke(lambda x: x["person"] == person and x.get("key") == key)

    def revoke_person(self, person: str) -> int:
        """その人の token を全部（アプリ、connector、作り直し用）取り消す。取り消した数。"""
        return self._revoke(lambda x: x["person"] == person)

    def forget_person(self, person: str) -> int:
        """その人の行を、期限を待たずに台帳から外す（人を消す時。§5.27 の 29）。外した数。

        行が無ければ check も use_refresh も断る。30 秒の間の組（メモリ）も、その人の物は捨てる。
        """
        now = self.clock()
        with locked(self.path):
            rows = self._read()
            mine = [r for r in rows if r["person"] == person]
            if mine:
                gone = {r["sha256"] for r in mine}
                rows[:] = [r for r in rows if r["person"] != person]
                self._write(rows, now)
                with self._lock:
                    for k in [k for k, g in self._grace.items() if k in gone or token_hash(g[2]) in gone]:
                        del self._grace[k]
        return len(mine)

    # ---- 本人の頁

    def apps(self, person: str) -> list[dict]:
        """その人の生きているアプリの入口（app の token の行）の一覧。作った順。token の値もハッシュも出さない。

        {"id": 取り消す時に渡す行の id, "created": 作った日時, "last_used": 最後に使った日時}。
        """
        now = self.clock()
        out = [
            {"id": r["id"], "created": r.get("created", ""), "last_used": r.get("last_used") or ""}
            for r in self._index().values()
            if r["person"] == person
            and r["kind"] == APP
            and not r.get("revoked")
            and _epoch(r["expires"]) > now
        ]
        return sorted(out, key=lambda x: x["created"])

    def connectors(self, person: str) -> list[dict]:
        """繋がっている Claude の一覧（一つの繋ぎに一行）。token の値もハッシュも出さない。

        {"family": 取り消す時に渡す家族, "client_id", "scope": [...], "since": 繋いだ日時, "last_used": 最後に使った日時}。
        生きている connector の token か作り直し用（使っていない物）が在る繋ぎだけ。
        """
        now = self.clock()
        mine = [
            r for r in self._index().values() if r["person"] == person and r["kind"] in (CONNECTOR, REFRESH)
        ]
        live = {
            r["family"]
            for r in mine
            if not r.get("revoked")
            and _epoch(r["expires"]) > now
            and not (r["kind"] == REFRESH and r.get("used"))
        }
        out: dict[str, dict] = {}
        for r in mine:
            f = r.get("family")
            if f not in live:
                continue
            row = out.setdefault(
                f,
                {
                    "family": f,
                    "client_id": r.get("client_id"),
                    "scope": list(r["scope"]),
                    "since": r.get("since", ""),
                    "last_used": "",
                },
            )
            row["last_used"] = max(row["last_used"], r.get("last_used") or "")
        return sorted(out.values(), key=lambda x: x["since"])
