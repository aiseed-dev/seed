# SPDX-License-Identifier: AGPL-3.0-or-later
"""持ち出し（設計書 §5.27 の 28）。その人のフォルダーの全部を zip で流しながら作る（一時のファイルを作らない）。

入れるのはフォルダーの中の普通のファイルだけ。link（ファイルも dir も）と、外を指す道は入れない。
ファイルは link を辿らずに開く（O_NOFOLLOW）。開いた物が普通のファイルでなければ飛ばす。
zip の中の名は seed/<フォルダーからの相対の道>。
"""

from __future__ import annotations

import os
import stat
import threading
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path

COPY = 1024 * 1024
TOP = "seed"


class _Pipe:
    """zipfile が書く先。書かれた物を溜め、流す側が take で取る（seek の出来ない流れ）。"""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.pos = 0

    def write(self, b) -> int:
        self.buf += b
        self.pos += len(b)
        return len(b)

    def tell(self) -> int:
        return self.pos

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        out = bytes(self.buf)
        self.buf.clear()
        return out


def regular_files(folder: Path) -> Iterator[tuple[str, Path]]:
    """フォルダーの中の普通のファイル（相対の道、道）。link と、普通のファイルでない物は入れない。名の順。"""
    root = str(folder)
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            continue
        dirs = []
        for e in entries:
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISDIR(st.st_mode):
                dirs.append(e.path)
            elif stat.S_ISREG(st.st_mode):
                yield os.path.relpath(e.path, root).replace(os.sep, "/"), Path(e.path)
        stack.extend(reversed(dirs))


def stream_zip(folder: Path) -> Iterator[bytes]:
    """フォルダーの zip を塊で返す（流しながら作る）。"""
    pipe = _Pipe()
    with zipfile.ZipFile(pipe, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
        for rel, path in regular_files(folder):
            try:
                fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            except OSError:
                continue  # 消えた、link に替わった
            with os.fdopen(fd, "rb") as src:
                st = os.fstat(src.fileno())
                if not stat.S_ISREG(st.st_mode):
                    continue
                when = time.localtime(max(st.st_mtime, 315532800))[:6]  # zip は 1980 年より前を書けない
                info = zipfile.ZipInfo(f"{TOP}/{rel}", date_time=when)
                info.external_attr = (st.st_mode & 0xFFFF) << 16
                info.compress_type = zipfile.ZIP_STORED
                with zf.open(info, "w", force_zip64=True) as dst:
                    while buf := src.read(COPY):
                        dst.write(buf)
                        if len(pipe.buf) >= COPY:
                            yield pipe.take()
            if pipe.buf:
                yield pipe.take()
    if pipe.buf:
        yield pipe.take()


STALE = 120.0  # 流す塊が、この秒の間一つも出なければ、持ち出しの印は空いた物と見る（検-102）


class Exports:
    """一人に同じ時に一つ（§5.27 の 28）。

    印は時刻を持ち、塊を一つ流すたびに延ばす。STALE 秒延びなければ空いた物と見る（流す所が一度も
    動かずに捨てられても、ずっと残らない）。答えの後片付け（background）でも外す。
    """

    def __init__(self, clock=time.monotonic) -> None:
        self.clock = clock
        self._busy: dict[str, float] = {}
        self._lock = threading.Lock()

    def busy(self, person: str) -> bool:
        with self._lock:
            t = self._busy.get(person)
            if t is not None and self.clock() - t > STALE:
                del self._busy[person]
                return False
            return t is not None

    def claim(self, person: str) -> bool:
        if self.busy(person):
            return False
        with self._lock:
            if person in self._busy:
                return False
            self._busy[person] = self.clock()
            return True

    def _touch(self, person: str) -> None:
        with self._lock:
            if person in self._busy:
                self._busy[person] = self.clock()

    def release(self, person: str) -> None:
        with self._lock:
            self._busy.pop(person, None)

    def stream(self, person: str, folder: Path) -> Iterator[bytes]:
        """claim の済んだ人の zip を流す。流し終えるか、途中で切れたら release する。"""
        try:
            for chunk in stream_zip(folder):
                self._touch(person)
                yield chunk
        finally:
            self.release(person)
