# SPDX-License-Identifier: AGPL-3.0-or-later
"""要求の本文を、大きさと時間の上限の中で受ける部品（検-058、検-065）。

公開の seed（main.py、login.py）と預かり（seed hold。設計書 §5.27）が同じ物を使う。
ここは seed.server.main を import しない（main は import した時に app を作る）。

- `_counted`: 本文を数えながら渡す（口の中で自分で数える時）。
- `BodyLimit`: 表の口の本文を、関数に入る前に層で受ける（型で受ける口）。どの口を数えるかは `limit_of` で渡す。
- 超えれば 413 `too_large`、止まれば 408 `timeout`。答えは `_error` の形（{"error": ..., ...}）。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers

BODY_WAIT = 20.0  # 本文の次の塊を待つ秒。来なければ 408 で答えて終える（検-065）
# 本文の全部を受ける秒は、大きさを BODY_RATE_MIN で送る時間（下限 BODY_TOTAL_MIN）。少しずつ送り続けて口を
# 何時間も塞ぐ相手を切る。遅いスマートフォンの回線（64 KB/秒）でも一番大きい本文を送り切れる長さにする（検-065）
BODY_TOTAL_MIN = 20.0
BODY_RATE_MIN = 64 * 1024
SLOW = "本文が途中で止まりました。もう一度送ってください。"
TOO_LARGE_BODY = "本文が大きすぎます"


class TooLarge(Exception):
    pass


class SlowBody(Exception):
    """本文の次の塊が BODY_WAIT 秒来なかったか、全部が body_total 秒で来なかった。create_app の扱いが 408 で答える。"""


def _error(status: int, error: str, **extra) -> JSONResponse:
    return JSONResponse({"error": error, **extra}, status_code=status)


def body_total(size: int) -> float:
    """size バイトの本文の全部を受ける秒。数 KB の口は 20 秒、話す（約 23 MB）は約 6 分。"""
    return max(BODY_TOTAL_MIN, size / BODY_RATE_MIN)


def _declared(request: Request) -> int | None:
    """Content-Length の値。無い・数でなければ None。"""
    try:
        n = int(request.headers.get("content-length") or 0)
    except ValueError:
        return None
    return n if n > 0 else None


async def _next(it: AsyncIterator[bytes]) -> bytes:
    return await it.__anext__()


async def _counted(stream: AsyncIterator[bytes], limit: int, size: int | None = None) -> AsyncIterator[bytes]:
    """本文を数えながら渡す。limit を超えれば TooLarge、次の塊が BODY_WAIT 秒来なければ SlowBody。

    全部を受ける時間は body_total（size は Content-Length。無ければ limit の大きさで数える）。
    """
    n = 0
    it = aiter(stream)
    loop = asyncio.get_running_loop()
    end = loop.time() + body_total(min(size, limit) if size else limit)
    while True:
        left = end - loop.time()
        if left <= 0:
            raise SlowBody
        try:
            chunk = await asyncio.wait_for(_next(it), min(BODY_WAIT, left))
        except StopAsyncIteration:
            return
        except TimeoutError:
            raise SlowBody from None
        n += len(chunk)
        if n > limit:
            raise TooLarge
        yield chunk


class BodyLimit:
    """表の口の本文を、上限まで受けてから渡す（検-058、検-065）。ASGI のままの層。

    limit_of(method, path) がその口の上限を返す（数えない口は None）。
    Content-Length が上限を超える物は読まずに 413。無い・偽る物は、受けながら数えて超えた所で 413（_counted と同じ答え）。
    次の塊が BODY_WAIT 秒、全部が body_total 秒（数 KB なので 20 秒）で来なければ 408。上限は数 KB なので、
    受けた物はメモリに置いて、一つの塊でアプリに渡す。
    FastAPI は本文を読む所の誤りを 400 に変えるので、受けるのを層の中で済ませる。
    """

    def __init__(self, app, limit_of: Callable[[str, str], int | None]) -> None:
        self.app = app
        self.limit_of = limit_of

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or (limit := self.limit_of(scope["method"], scope["path"])) is None:
            await self.app(scope, receive, send)
            return
        try:
            declared = int(Headers(scope=scope).get("content-length") or 0)
        except ValueError:
            declared = 0
        if declared > limit:
            await _error(413, "too_large", detail=[TOO_LARGE_BODY])(scope, receive, send)
            return
        chunks: list[bytes] = []
        n = 0
        loop = asyncio.get_running_loop()
        end = loop.time() + body_total(limit)
        while True:
            left = end - loop.time()
            try:
                if left <= 0:
                    raise TimeoutError
                message = await asyncio.wait_for(receive(), min(BODY_WAIT, left))
            except TimeoutError:
                await _error(408, "timeout", detail=[SLOW])(scope, receive, send)
                return
            if message["type"] != "http.request":
                return  # 相手が切った。答える先が無い
            body = message.get("body", b"")
            n += len(body)
            if n > limit:
                await _error(413, "too_large", detail=[TOO_LARGE_BODY])(scope, receive, send)
                return
            chunks.append(body)
            if not message.get("more_body", False):
                break
        whole = b"".join(chunks)
        given = False

        async def replay():
            nonlocal given
            if given:
                return await receive()  # 後は切れた知らせだけ
            given = True
            return {"type": "http.request", "body": whole, "more_body": False}

        await self.app(scope, replay, send)
