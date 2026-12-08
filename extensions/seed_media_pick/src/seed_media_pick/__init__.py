# SPDX-License-Identifier: AGPL-3.0-or-later
"""スマートフォンの写真ライブラリーから写真と動画を選ぶ（seed のスマートフォンのアプリ）。

選んだ物は端末の側でアプリの一時の場所（seed-pick/）に写し、その道を返す。
- iPhone: Apple の写真の選び手（PHPicker）。写真は元の形で受け、JPEG はそのまま、HEIC などは ImageIO で
  JPEG に直す（EXIF と GPS を写したまま）。動画はそのまま写す。
- Android: 写真の選び手（ACTION_PICK_IMAGES）に位置を求める印を付けて開く。無い端末は ACTION_OPEN_DOCUMENT と
  ACCESS_MEDIA_LOCATION と setRequireOriginal。どちらもバイトのまま写し、HEIC・HEIF は ImageDecoder で JPEG に直して
  撮った所・時・機械の EXIF を写す（Android 9 から。画は立てて、向きは 1）。
- どちらも、直せなかった HEIC は元の形のまま渡す（アプリの側が、入れられない訳を一行で言う）。
"""

from __future__ import annotations

import flet as ft

__all__ = ["MediaPick"]


@ft.control("SeedMediaPick")
class MediaPick(ft.Service):
    """写真ライブラリーから選ぶ口。"""

    async def pick(self, max: int = 6) -> list[dict]:
        """選ばせ、選んだ物を返す。何も選ばずに閉じれば空。

        一つは {"path": 写しの道, "kind": "photo" | "video", "original": True | False | None}。
        original は、端末が場所を外さずに渡したと分かれば True、外したかも知れなければ False、分からなければ None。
        """
        got = await self._invoke_method("pick", {"max": int(max)})
        return [dict(x) for x in got or [] if isinstance(x, dict) and x.get("path")]

    async def clear(self) -> None:
        """一時の場所（seed-pick/）を空にする。"""
        await self._invoke_method("clear")
