# SPDX-License-Identifier: AGPL-3.0-or-later
"""外の AI に送る前の許し（設計書 §5.30 の 1）。

読む、話す、草の名を調べる時に、写真と言葉を外の AI（Anthropic の Claude、Pl@ntNet）へ送る前に、ID ごとに一度、
何をどこへ送るかを窓で見せ、「送る」「送らない」を聞く。答えは ID の置き場の consent.toml に覚える（秘密ではないので
credentials.toml には置かない。SEED_CREDENTIALS が在っても ID ごと）。歯車の「外の AI に送る」で取り消すと、次に送る時に
また聞く。

答えは送り先ごと: 「Anthropic へ直に」「家の PC <URL> の Claude Code から」「招待のサーバー <URL> から」「Pl@ntNet へ直に」
「サーバー <URL> から Pl@ntNet へ」。窓に見せた送り先の答えだけを使う（Anthropic へ直に、と見せた答えで、招待のサーバーの
人に写真を渡さない）。読む所を替えたり URL を替えたりすると、新しい送り先で一度聞く。

聞かない物: 預かり（seed hold）へ送るだけの道（AI を動かさない。§5.27 の 24）と、PC の手元の Claude Code（本人がこの PC で
入れてログインした Claude Code に、本人の記録のフォルダーを渡す。ストアに出すアプリには無い道）。

窓を待つ間に ID か記録を替えた時は（§5.28 の検-121 と同じ類）、答えを覚えず、送らない。前の ID の許しで、次の ID の物を
送らない様に。
"""

from __future__ import annotations

import asyncio
import json
import logging
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import flet as ft

from seed import client
from seed import ids as ids_mod
from seed.app import theme

if TYPE_CHECKING:
    from seed.app.main import App

log = logging.getLogger("seed.app.consent")

YES, NO = "yes", "no"
ANTHROPIC = "anthropic"  # 自分の鍵で、この端末から Anthropic へ直に
PLANTNET = "plantnet"  # 本人の Pl@ntNet の鍵（PLANTNET_API_KEY）で、この端末から直に


# ---------------------------------------------------------------- 送り先


async def claude_to(app: App, via: str) -> str | None:
    """Claude を呼ぶ所 via の送り先。聞かない道（手元の Claude Code）は None。"""
    if via == "key":
        return ANTHROPIC
    if via == "server":
        server = app.settings.reader  # 家の PC が決まっていればその PC（設計書 §5.34 の 2）
        # 家の PC か。古い形は URL ごとに一度だけ聞く（覚えている）
        home = app.settings.to_home or await asyncio.to_thread(client.is_home, server)
        return f"{'home' if home else 'server'} {server}"
    return None


def plant_to(app: App, via: str) -> str:
    """草の名を調べる所 via（"local" は本人の鍵、"server" はサーバーの鍵）の送り先。"""
    return PLANTNET if via == "local" else f"plantnet {app.settings.server}"


def _host(url: str) -> str:
    try:
        return urlsplit(url).netloc or url
    except ValueError:
        return url


def where_text(app: App, to: str) -> str:
    """送り先の言い方（窓と歯車）。"""
    kind, _, url = to.partition(" ")
    if kind == "plantnet":
        return app.t("ai_to_plantnet_server", host=_host(url)) if url else app.t("ai_to_plantnet")
    if kind in ("home", "server"):
        return app.t(f"ai_to_{kind}", host=_host(url))
    return app.t("ai_to_anthropic")


def what_text(app: App, to: str) -> str:
    return app.t("ai_what_plantnet" if to.startswith("plantnet") else "ai_what_claude")


# ---------------------------------------------------------------- 覚える（ID の置き場の consent.toml）


def path_of(ident: str) -> Path:
    return ids_mod.consent_file(ident)


def stored(ident: str) -> dict[str, str]:
    """その ID の答え {送り先: "yes" か "no"}。無い・読めない時は空（また聞く）。"""
    try:
        data = tomllib.loads(path_of(ident).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as ex:
        log.info("consent unreadable: %s", type(ex).__name__)
        return {}
    got = data.get("send")
    if not isinstance(got, dict):
        return {}
    return {str(k): v for k, v in got.items() if v in (YES, NO)}


def answer_of(ident: str, to: str) -> str | None:
    return stored(ident).get(to)


def _write(ident: str, answers: dict[str, str]) -> bool:
    """答えを書く。書けたか。一覧から外された ID の置き場には書かない（§5.28 の検-123 と同じ考え）。"""
    path = path_of(ident)
    if ids_mod.removed_place(path):
        return False
    lines = [
        "# 外の AI に送ってよいか（設計書 §5.30 の 1）。秘密ではない。歯車の「外の AI に送る」で取り消せる",
        "[send]",
    ]
    # TOML の基本の文字列は JSON の文字列と同じ書き方で書ける
    lines += [f"{json.dumps(k, ensure_ascii=False)} = {json.dumps(v)}" for k, v in answers.items()]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as ex:
        log.info("consent not written: %s", type(ex).__name__)
        return False
    return True


def remember(ident: str, to: str, answer: str) -> bool:
    answers = stored(ident)
    answers[to] = answer
    return _write(ident, answers)


def revoke(ident: str, to: str) -> bool:
    """答えを取り消す（次に送る時に、また窓を出す）。"""
    answers = stored(ident)
    if answers.pop(to, None) is None:
        return False
    return _write(ident, answers)


# ---------------------------------------------------------------- 聞く


def _say(app: App, word: str, keep=None) -> None:
    """送らなかった一行。keep は言葉を端末の記録に残す手（残せたら、その事も同じ一行に）。"""
    from seed.app.talk import say

    text = app.t(word)
    if keep is not None and keep():
        text += "\n" + app.t("ai_words_kept")
    say(app, text)


def window(app: App, to: str, answer) -> ft.AlertDialog:
    """何を、どこへ送るかを見せる窓。answer(True/False/None) は窓が閉じ終わってから、押された方を受ける
    （押さずに閉じた時は None）。

    押した時に先に答えると、待っていた側が話すに一行出して画面を作り直すのが、窓の閉じ終わりより先になり、
    窓が残る（App.close_dialogs）。押した方を覚えてから閉じ、閉じ終わり（dismiss）で答える。
    """
    # 押した方。dismiss は押して閉じた時にも来るので、これで「答えずに閉じた」と分ける
    picked: list[bool] = []

    def press(yes: bool):
        async def h(e) -> None:
            if picked:  # 二度押し
                return
            picked.append(yes)
            await app.close_dialogs(upto=d)
            answer(yes)  # dismiss が返らなかった時

        return h

    d = ft.AlertDialog(
        modal=True,
        title=ft.Text(app.t("ai_title")),
        content=ft.Column(
            [
                theme.body(app.t("ai_what", what=what_text(app, to))),
                theme.body(app.t("ai_where", where=where_text(app, to))),
                theme.muted(app.t("ai_why_plantnet" if to.startswith("plantnet") else "ai_why_claude")),
                theme.muted(app.t("ai_note")),
            ],
            tight=True,
            spacing=8,
            width=min(420, theme.fit_width(getattr(app.page, "width", None)) - 48),
        ),
        actions=[
            ft.TextButton(app.t("ai_no"), on_click=press(False)),
            ft.FilledButton(app.t("ai_yes"), on_click=press(True)),
        ],
    )
    # 閉じ終わり。押さずに閉じた（戻るの印、開き直しで閉じた）は None
    d.on_dismiss = lambda e: answer(picked[0] if picked else None)
    return d


async def ask(app: App, to: str) -> bool | None:
    """窓を出して待つ。True＝送る、False＝送らない、None＝答えずに閉じた（ID を替えて閉じた時も）。"""
    loop = asyncio.get_running_loop()
    got: asyncio.Future = loop.create_future()

    def answer(yes: bool | None) -> None:
        if not got.done():
            got.set_result(yes)

    wait = app.state.get("pending")  # 話すの待つ間の印（「Claude が考えています…」）
    if wait is not None:  # 答えを待つ間は回る印を出さず、「送る」の後に出す（窓を出す前に作り直す）
        wait["asking"] = True
        app.refresh()
    app.page.show_dialog(window(app, to, answer))
    app.page.update()
    yes = await got  # 窓が閉じ終わってから返る（この後に画面を作り直してよい）
    if wait is not None:
        wait.pop("asking", None)
        if yes and app.state.get("pending") is wait:
            app.refresh()
    return yes


async def _ok(app: App, to_of, keep=None) -> bool:
    """送ってよいか。答えが無ければ窓で聞く。送らない時は話すに一行出して False。"""
    st, ident = app.settings, app.ident  # 聞き始めの ID と設定（待つ間に替えたら送らない。検-121 と同じ類）
    to = await to_of()
    if to is None:
        return app.settings is st
    if app.settings is not st or app.ident != ident:
        return False
    have = answer_of(ident, to)
    if have == YES:
        return True
    if have == NO:
        _say(app, "ai_refused", keep)
        return False
    yes = await ask(app, to)
    if app.settings is not st or app.ident != ident:  # 窓を待つ間に ID か記録を替えた: 覚えず、送らない
        return False
    if yes is None:
        _say(app, "ai_not_answered", keep)
        return False
    remember(ident, to, YES if yes else NO)
    if not yes:
        _say(app, "ai_refused", keep)
    return yes


async def claude_ok(app: App, via: str, keep=None) -> bool:
    """写真と言葉を Claude へ送ってよいか（via は talk.route の値）。keep は送らない時に言葉を端末に残す手。"""

    async def to():
        return await claude_to(app, via)

    return await _ok(app, to, keep)


async def plant_ok(app: App, via: str) -> bool:
    """写真を Pl@ntNet へ送ってよいか。"""

    async def to():
        return plant_to(app, via)

    return await _ok(app, to)


# ---------------------------------------------------------------- 歯車


def rows(app: App, changed) -> list[ft.Control]:
    """歯車の「外の AI に送る」の行。答えごとに送り先と「取り消す」。changed() は取り消した後に呼ぶ（描き直す）。"""
    ident = app.ident
    answers = stored(ident)
    if not answers:
        return [theme.muted(app.t("ai_none"))]

    def drop(to: str):
        def h(e) -> None:
            revoke(ident, to)
            changed()

        return h

    out: list[ft.Control] = []
    for to, answer in answers.items():
        state = app.t("ai_state_yes" if answer == YES else "ai_state_no")
        out.append(
            ft.Row(
                [
                    ft.Container(ft.Text(f"{where_text(app, to)}: {state}", size=13), expand=True),
                    ft.TextButton(app.t("ai_revoke"), on_click=drop(to)),
                ],
                spacing=4,
            )
        )
    out.append(theme.muted(app.t("ai_revoke_note")))
    return out
