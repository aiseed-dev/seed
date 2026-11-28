# SPDX-License-Identifier: AGPL-3.0-or-later
"""預かりの口が共に使う物（設計書 §5.27）。create_app が一つ作り、B の mount(app, ctx) にも渡す。

- settings、people、tokens: 段 1 の台帳（hold/settings.py、people.py、tokens.py）。
- passkeys_path、passkeys: 預かりのパスキーのファイル（root/passkeys.json）と、読む側（PasskeyBook）。
- sign: パスキーで入る手（hold/sign.py）。windows: 「Claude と繋ぐ」の窓（hold/windows.py）。
- tries: 間違いを番地ごとに数える（§5.27 の 14。鍵ごとの数えは sign が持つ）。
- active: 走っている受け（消す時に待つ。§5.27 の 29 の (c)）。
- audit(person, action, detail): 記録（SEED_AUDIT）に一行。人の id と操作の名だけ。中身、座標、token は書かない（31）。
  SEED_AUDIT が無いか、署名の鍵が無ければ書かない（gate.Journal と同じ）。
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict
from collections.abc import Callable
from contextlib import contextmanager

from ..server import gate
from ..server import passkey as PK
from ..server.limits import Tries
from .people import People
from .settings import HoldSettings
from .tokens import HoldTokens
from .windows import Windows

# 番地ごとの間違いの数え（§5.27 の 14）。携帯の回線は幾人もが一つの番地を分け合うので、鍵ごとの数え
# （sign.KEY_TRIES）より緩くする。数えるのは、知らない鍵、違う登録用のコード、違う受け取りコード
IP_TRIES = 30
IP_WINDOW = 600.0
IP_BLOCK = 600.0
TAIL_MAX = 5000  # 本人の頁の「道具ごとの行」で、記録の終わりから読む行の数
WAIT_MAX = 300.0  # 消す時に、走っている受けを待つ上限（秒）。受けは本文の待ちと解く時間で切れる


ACTIVE_MAX = 2  # 一人が同じ時に走らせられる受けの数（検-100）。超えた分は本文を読む前に断る
# 写真の束（本文をメモリに持つ受け）を全部の人で同じ時に幾つまでか（検-100 の残り、検-108）。
# 動画の塊は盤に流すのでメモリを使わず、ここに数えない（人ごとの 2 本と盤の取り置きだけ）
PHOTO_SLOTS = 6
SLOT_WAIT = 3.0  # 空きが無い時に待つ秒。待っても空かなければ断る


class Busy(Exception):
    """受けが、もう上限まで走っている。everyone が True なら全部の人の上限、False ならその人の上限。"""

    def __init__(self, person: str, everyone: bool = False) -> None:
        super().__init__(person)
        self.everyone = everyone


class Slots:
    """全部の人で同じ時に幾つまで、の数え（写真の束）。空きが無ければ wait 秒まで待つ。"""

    def __init__(self, n: int = PHOTO_SLOTS, wait: float = SLOT_WAIT) -> None:
        self.n = n
        self.wait = wait
        self._sem = threading.BoundedSemaphore(n)

    def take(self) -> bool:
        """一つ取る。wait 秒待っても空かなければ False（呼ぶ側は断る）。thread の中で呼ぶ（待つので）。"""
        return self._sem.acquire(timeout=self.wait)

    def give(self) -> None:
        self._sem.release()


class PersonLocks:
    """人の id ごとの錠（検-091）。同じ人の受け（写真を置く、動画の始め・塊の数え・仕上げ）を一つずつに。

    錠は、置く所の中で入れ子に取ってよい（RLock）。錠は過程の中だけ。管理の命令（別の過程）とは、
    受け口が置く前と後に台帳をファイルから読み直す事で合わせる（receive._Writes）。
    """

    def __init__(self) -> None:
        self._locks: dict[str, threading.RLock] = {}
        self._lock = threading.Lock()

    def of(self, person: str) -> threading.RLock:
        with self._lock:
            lk = self._locks.get(person)
            if lk is None:
                lk = self._locks[person] = threading.RLock()
            return lk


class Active:
    """人ごとの、走っている受けの数。受けは enter の中で動き、消す手は wait で 0 になるのを待つ。

    受けは enter に入ってから人の台帳を見る（folder）。消す手は閉じた印を書いてから wait を呼ぶ。
    なので、閉じた後に始まった受けは folder で断られ、閉じる前に始まった受けは wait が待つ。
    """

    def __init__(self) -> None:
        self._n: dict[str, int] = defaultdict(int)
        self._cond = threading.Condition()

    @contextmanager
    def enter(self, person: str, limit: int | None = None):
        """受けを一つ数える。limit を渡せば、その人がもう limit 本走っている時は Busy（数えない）。

        全部の人の上限は、写真の束だけに掛ける（Slots。動画の塊は盤に流すのでメモリを使わない。検-108）。
        """
        with self._cond:
            if limit is not None and self._n.get(person, 0) >= limit:
                raise Busy(person)
            self._n[person] += 1
        try:
            yield
        finally:
            with self._cond:
                self._n[person] -= 1
                if self._n[person] <= 0:
                    del self._n[person]
                self._cond.notify_all()

    def running(self, person: str) -> int:
        with self._cond:
            return self._n.get(person, 0)

    def wait(self, person: str, timeout: float = WAIT_MAX) -> None:
        """その人の受けが 0 になるまで待つ。timeout 秒を過ぎれば TimeoutError（消す手は閉じたまま止まる）。"""
        with self._cond:
            if not self._cond.wait_for(lambda: self._n.get(person, 0) == 0, timeout):
                raise TimeoutError("走っている受けが終わらない")


class HoldContext:
    """預かりの口が共に使う物。env は記録の署名の鍵を探す環境変数（無ければ os.environ）。"""

    def __init__(
        self,
        settings: HoldSettings,
        *,
        people: People | None = None,
        tokens: HoldTokens | None = None,
        disk_free: Callable[[], int] | None = None,
        env: dict | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        from .sign import Sign  # sign は ctx を受けるので、ここで読む

        self.settings = settings
        self.people = people or People(settings, disk_free=disk_free)
        self.tokens = tokens or HoldTokens(settings, self.people)
        self.passkeys_path = settings.passkeys_file
        self.passkeys = PK.PasskeyBook(self.passkeys_path)
        self.journal = gate.Journal(settings.audit, env)
        self.windows = Windows(clock=clock)
        self.tries = Tries(tries=IP_TRIES, window=IP_WINDOW, block=IP_BLOCK, clock=clock)
        self.active = Active()
        self.locks = PersonLocks()
        self.photo_slots = Slots()
        # 受け口が答えた観察（人の id → 観察の名 → 答えた時。作った時も、在る観察に足した時も）。分けて送った束を一つの観察に足すため。メモリだけ
        self.made_observations: dict[str, dict[str, float]] = {}
        self.sign = Sign(self, clock=clock)

    def site(self) -> tuple[str, str] | None:
        """パスキーの（名、元）。預かりの URL（SEED_HOLD_URL）から。ブラウザーが断る形、無い時は None。"""
        return PK.site(self.settings.public_url)

    def passkey_ready(self) -> bool:
        return PK.available() and self.site() is not None

    def audit(self, person: str | None, action: str, detail: str = "") -> None:
        """記録に一行。actor は人の id（分からなければ "?"）。detail は短い語だけ（中身、座標、token を入れない）。"""
        self.journal.record(person or "?", action, detail)

    def audit_lines(self, person: str, limit: int = 100) -> list[dict]:
        """その人の記録の行（新しい物が先、limit まで）。{"ts", "action", "detail"}。本人の頁の「道具ごとの行」。

        記録の終わりの TAIL_MAX 行から、actor が人の id の物だけを引く。記録を書いていなければ空。
        """
        out = []
        for r in self.journal.tail(TAIL_MAX):
            if r.get("actor") == person:
                out.append({k: r.get(k) for k in ("ts", "action", "detail")})
                if len(out) >= limit:
                    break
        return out
