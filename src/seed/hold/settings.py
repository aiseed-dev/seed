# SPDX-License-Identifier: AGPL-3.0-or-later
"""預かりの設定（設計書 §5.27）。環境変数から読む。

置き場の道は、どれも root から決め打ちで作る。外から来た名（呼び名、写真の名、要求の中の道）では組まない。
人のフォルダーの道は people.People.folder だけが返す（§5.27 の 20）。ここに在るのは台帳と一時の置き場まで。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ENV_ROOT = "SEED_HOLD_ROOT"  # 例 /srv/seed-hold（置き場）
ENV_URL = "SEED_HOLD_URL"  # 例 https://hold.aiseed.dev（パスキーの名と元、/mcp の URL の元）
ENV_QUOTA = "SEED_HOLD_QUOTA_BYTES"
ENV_FLOOR = "SEED_HOLD_DISK_FLOOR_BYTES"
ENV_DECODER = "SEED_HOLD_DECODER"  # 写真を解くサービスの unix socket の道（§5.27 の 22）
ENV_AUDIT = "SEED_AUDIT"

GB = 1024**3
QUOTA_BYTES = 5 * GB  # 人ごとの置ける量の既定（§5.27 の「まだ決めていない事」。写真で数千枚）
DISK_FLOOR_BYTES = 2 * GB  # ディスクの空きの下限の既定。切ったら全部の人の受けを断る（§5.27 の 23）


class HoldSettingsError(ValueError):
    """設定の値が違う。"""


def _bytes(env: dict, key: str, default: int) -> int:
    raw = (env.get(key) or "").strip()
    if not raw:
        return default
    try:
        n = int(raw)
    except ValueError:
        raise HoldSettingsError(f"{key} はバイトの数で書く") from None
    if n <= 0:
        raise HoldSettingsError(f"{key} は 1 以上")
    return n


def _path(env: dict, key: str) -> Path | None:
    raw = (env.get(key) or "").strip()
    return Path(raw).expanduser() if raw else None


@dataclass(frozen=True)
class HoldSettings:
    root: Path
    public_url: str = ""
    quota_bytes: int = QUOTA_BYTES
    disk_floor_bytes: int = DISK_FLOOR_BYTES
    decoder: Path | None = None  # 無ければ写真を解くのは一仕事一過程の subprocess
    audit: Path | None = None

    def __post_init__(self) -> None:
        if not Path(self.root).is_absolute():
            raise HoldSettingsError(f"{ENV_ROOT} は絶対の道で書く")
        object.__setattr__(self, "root", Path(self.root))

    @classmethod
    def from_env(cls, env: dict | None = None) -> HoldSettings:
        """環境変数から。SEED_HOLD_ROOT が無い・絶対の道でなければ HoldSettingsError。"""
        env = os.environ if env is None else env
        root = _path(env, ENV_ROOT)
        if root is None:
            raise HoldSettingsError(f"{ENV_ROOT} が無い（預かりの置き場）")
        return cls(
            root=root,
            public_url=(env.get(ENV_URL) or "").strip(),
            quota_bytes=_bytes(env, ENV_QUOTA, QUOTA_BYTES),
            disk_floor_bytes=_bytes(env, ENV_FLOOR, DISK_FLOOR_BYTES),
            decoder=_path(env, ENV_DECODER),
            audit=_path(env, ENV_AUDIT),
        )

    # ---- 置き場の道（root から決め打ち）

    @property
    def people_file(self) -> Path:
        return self.root / "people.json"

    @property
    def tokens_file(self) -> Path:
        return self.root / "tokens.json"

    @property
    def passkeys_file(self) -> Path:
        return self.root / "passkeys.json"

    @property
    def people_dir(self) -> Path:
        """人のフォルダーの親。人のフォルダーそのものは people.People.folder で引く。"""
        return self.root / "people"

    @property
    def tmp_dir(self) -> Path:
        """一時の置き場。置き場（root）の中（§5.27 の 23。systemd の PrivateTmp の /tmp は使わない）。"""
        return self.root / "tmp"

    def make_dirs(self) -> None:
        """people/ と tmp/ を 700 で作る（在れば許可を 700 に直す）。root は作らない（根は root の利用者が置く時に作る）。

        root が無ければ HoldSettingsError。people/ か tmp/ が link なら断る（外を指させない）。
        """
        if not self.root.is_dir():
            raise HoldSettingsError(f"預かりの置き場が無い: {self.root}")
        for d in (self.people_dir, self.tmp_dir):
            if d.is_symlink():
                raise HoldSettingsError(f"{d.name}/ が link になっている")
            d.mkdir(mode=0o700, exist_ok=True)
            os.chmod(d, 0o700)
