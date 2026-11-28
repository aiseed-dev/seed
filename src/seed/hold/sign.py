# SPDX-License-Identifier: AGPL-3.0-or-later
"""パスキーで入る手を一つに（設計書 §5.27 の 13、14、17、§5.22）。A2 の /login と /me/reauth、B の /authorize が使う。

- begin(purpose, bind) で問いの値を作り、bind（その許しの中身）と一緒にメモリに覚える。5 分、一度だけ。
- finish(state_id, credential, bind) で答えを確かめ、人の id を返す。bind が覚えた物と違えば断る
  （問いの値を、別の許しの答えに使わせない。17）。
- 人が開いているかは People.passkey で見る（閉じた・止めた・消した人は断る）。
- 使った回数が前より戻った答えは断る（鍵の写しの印。前も今も 0 なら通す。§5.22）。
- 間違いは番地（ctx.tries）と鍵の番号（KEY_TRIES）の両方で数える（14）。携帯の回線は番地を分け合うので、
  知っている鍵の間違いは鍵で止め、番地の数えは緩い。問いの値が無い・古いだけの物は数えない（§5.22 と同じ）。
- 断る時は Rejected（passkey.Rejected と同じ物）。reason は短い語。鍵や問いの値は入れない。
- ブラウザーとの口は使う側が持つ。記録は「sign.<purpose>」の行を、人が分かった時だけここで書く。
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable

from ..server import passkey as PK
from ..server.limits import Tries, net_of

Rejected = PK.Rejected

KEY_TRIES = 10  # 一つの鍵の番号の間違いを window 秒に何回で止めるか
KEY_WINDOW = 600.0
KEY_BLOCK = 600.0
PURPOSE_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,31}\Z")
BIND_KEYS_MAX = 16
BIND_VALUE_MAX = 2048

# Rejected の reason
UNAVAILABLE = "unavailable"  # パスキーの用意が無い（預かりの URL が無い、部品が無い）
TRIES = "tries"  # 間違いを重ねた番地か鍵
STATE = "state"  # 問いの値が無い・古い・使い済み
BIND = "bind"  # 覚えた許しの中身と違う
# ほかに passkey.py の form、verify、user、People.passkey の unknown、revoked、closed、suspended、store


def _clean_bind(bind) -> dict[str, str]:
    if not isinstance(bind, dict) or len(bind) > BIND_KEYS_MAX:
        raise ValueError("bind は 16 まで の str → str の表")
    for k, v in bind.items():
        if not isinstance(k, str) or not isinstance(v, str) or len(k) > 64 or len(v) > BIND_VALUE_MAX:
            raise ValueError("bind は str → str の表")
    return dict(bind)


class Sign:
    """パスキーで入る手。ctx は context.HoldContext（site、people、passkeys、passkeys_path、tries、audit を使う）。"""

    def __init__(self, ctx, clock: Callable[[], float] = time.monotonic) -> None:
        self.ctx = ctx
        self.pending = PK.Pending(clock=clock)
        self.key_tries = Tries(tries=KEY_TRIES, window=KEY_WINDOW, block=KEY_BLOCK, clock=clock)

    def ready(self) -> bool:
        return self.ctx.passkey_ready()

    def blocked(self, ip: str) -> float:
        """その番地を止めていれば残りの秒。止めていなければ 0。"""
        return self.ctx.tries.blocked(ip) if ip else 0.0

    def begin(self, purpose: str, bind: dict[str, str], *, ip: str = "") -> tuple[str, dict]:
        """問いの id と、ブラウザーの navigator.credentials.get に渡す options（base64url の JSON の形）。

        purpose は短い語（例 login、me、reauth、authorize）。bind はその許しの中身（str → str）。
        ip は客の番地（数えと、一つの番地が持てる問いの数に使う。無ければ数えない）。
        用意が無ければ Rejected("unavailable")、止めている番地なら Rejected("tries")。形が違えば ValueError。
        """
        if not isinstance(purpose, str) or not PURPOSE_RE.match(purpose):
            raise ValueError("purpose は短い語")
        bind = _clean_bind(bind)
        if not self.ready():
            raise Rejected(UNAVAILABLE)
        if self.blocked(ip):
            raise Rejected(TRIES)
        rp_id, _origin = self.ctx.site()
        options, challenge = PK.login_options(rp_id)
        state = self.pending.put(
            challenge, "login", {"purpose": purpose, "bind": bind}, net_of(ip) if ip else ""
        )
        return state, options

    def _fail(self, ip: str, cid: str | None = None) -> None:
        if ip:
            self.ctx.tries.fail(ip)
        if cid:
            self.key_tries.fail(f"key:{cid}")

    def finish(self, state_id: str, credential: dict, bind: dict[str, str], *, ip: str = "") -> str:
        """答えを確かめ、人の id を返す。だめなら Rejected。問いは一度だけ（断っても、もう使えない）。

        断る理由: unavailable、tries、state（問いが無い・古い・使い済み）、bind（覚えた許しと違う）、form、
        unknown（知らない鍵）、revoked（取り消した鍵）、closed・suspended（人が閉じている・止めている）、
        verify（確かめられない。回数の戻りも）、user（利用者の番号が違う）、store（書けない）。
        """
        if not self.ready():
            raise Rejected(UNAVAILABLE)
        if self.blocked(ip):
            raise Rejected(TRIES)
        try:
            bind = _clean_bind(bind)
        except ValueError:
            raise Rejected("form") from None
        taken = self.pending.take(str(state_id or ""), "login")
        if taken is None:
            raise Rejected(STATE)  # 数えない（ほかの人に押し出された本人が止まらない様に。state は長い乱数）
        challenge, extra = taken
        purpose = str(extra.get("purpose") or "")
        if extra.get("bind") != bind:
            self._fail(ip)
            raise Rejected(BIND)
        cid = PK.credential_id(credential)
        if cid is None:
            self._fail(ip)
            raise Rejected("form")
        if self.key_tries.blocked(f"key:{cid}"):
            raise Rejected(TRIES)
        entry, why = self.ctx.people.passkey(self.ctx.passkeys, cid)
        if entry is None:
            self._fail(ip, None if why == "unknown" else cid)
            raise Rejected(why)
        person = str(entry["person"])
        rp_id, origin = self.ctx.site()
        try:
            count = PK.verify_login(credential, challenge, rp_id, origin, entry)
        except Rejected as e:
            self._fail(ip, cid)
            self.ctx.audit(person, f"sign.{purpose}", f"断った: {e.reason}")
            raise
        try:
            PK.touch(self.ctx.passkeys_path, cid, count)
        except (PK.PasskeyError, OSError):
            raise Rejected("store") from None
        self.ctx.audit(person, f"sign.{purpose}", "通した")
        return person
