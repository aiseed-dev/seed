# SPDX-License-Identifier: AGPL-3.0-or-later
"""「Claude と繋ぐ」の窓（設計書 §5.27 の 17）。

本人が頁かアプリで「Claude と繋ぐ」を押してから LIFE 秒（10 分）の間だけ、その人の /authorize が通る。
窓はメモリだけに持つ（再起動すると閉じる。本人がもう一度押せばよい）。鍵は人の id。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

LIFE = 600.0  # 窓の命（秒）
KEEP = 10000  # 覚える数の上限（古く開けた物から捨てる）


class Windows:
    """人の id → 窓を閉じる時。clock は差し替えられる（テスト）。"""

    def __init__(self, life: float = LIFE, clock: Callable[[], float] = time.monotonic) -> None:
        self.life = float(life)
        self.clock = clock
        self._until: dict[str, float] = {}
        self._lock = threading.Lock()

    def open(self, person: str) -> None:
        """その人の窓を、今から life 秒開ける（開いていれば開け直す）。"""
        now = self.clock()
        with self._lock:
            for k in [k for k, u in self._until.items() if u <= now]:
                del self._until[k]
            self._until.pop(person, None)
            self._until[person] = now + self.life
            while len(self._until) > KEEP:
                del self._until[next(iter(self._until))]

    def is_open(self, person: str) -> bool:
        """その人の窓が開いているか。"""
        with self._lock:
            until = self._until.get(person)
            if until is None:
                return False
            if until > self.clock():
                return True
            del self._until[person]
            return False

    def close(self, person: str) -> None:
        """その人の窓を閉じる（繋いだ後、消した時）。開いていなくてもよい。"""
        with self._lock:
            self._until.pop(person, None)
