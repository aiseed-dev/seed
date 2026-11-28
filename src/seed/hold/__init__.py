# SPDX-License-Identifier: AGPL-3.0-or-later
"""預かり（seed hold）: ほかの人の記録を、その人だけのフォルダーに預かる（設計書 §5.27）。

- settings.py: 環境変数からの設定と、置き場の道（root から決め打ちで作る）。
- people.py: 人の台帳（人の id、呼び名、閉じた・消した印）、「人 → フォルダー」の唯一の関数、消す順、置ける量。
- tokens.py: 預かりの token の台帳（アプリ、connector、作り直し用。ハッシュだけ）。

ここから seed.server.main を import しない（main は import した時に app を作る）。
台帳の書き方の部品（write_json、locked）はここに置き、people.py と tokens.py が使う。
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
from pathlib import Path

from ..server import gate


@contextlib.contextmanager
def locked(path: Path):
    """台帳を読んで書き直す間の鍵。台帳の置き場（フォルダー）に flock をかける（gate._locked と同じ物）。

    people.json、tokens.json、passkeys.json は同じ root に在るので、三つとも同じ鍵になる。
    中で、もう一度この鍵を取らない（passkey.py の書き込みも、同じフォルダーの鍵を取る）。
    """
    with gate._locked(path):
        yield


def write_json(path: Path, data: dict) -> None:
    """一時のファイルを経て置き換えで書く。新しく作る時は 600。在る物の許可と持ち主は変えない（gate.save と同じ書き方）。

    置き換える前に盤へ書き切る（fsync）。一時のファイルの名は書くたびに違う。書けなければ消す。
    """
    path = Path(path)
    old = path.stat() if path.exists() else None
    mode = old.st_mode & 0o777 if old else 0o600
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        if old is not None:
            # 持ち主が今と違う時だけ直す（root が書き直した時。同じなら呼ばない。検-111）
            now = os.stat(tmp)
            if (now.st_uid, now.st_gid) != (old.st_uid, old.st_gid):
                try:
                    os.chown(tmp, old.st_uid, old.st_gid)
                except (OSError, AttributeError):
                    pass
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    # 置き換えた項を親に書き切る（電源が落ちても新しい台帳が残る。検-098 の 9）
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
