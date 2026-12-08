# SPDX-License-Identifier: AGPL-3.0-or-later
"""設定のフォーム（上の端の歯車）。Claude に繋がっていなくても、ここで繋ぎ先を入れられる。

作者 2026-11-07「スマートフォンの歯車を押したらきちんとフォームが表示されるようにして。現在の状態では入力をするところがない」。
話すの画面は欄を置かない作りのままで、繋ぐための値（家の PC、外のサーバー、読む所、自分の鍵）だけはここで入れる。
鍵と招待コードの値は、画面に伏せ字で出し、やり取りにも記録にもログにも残さない。

並びは端末の役で分ける（設計書 §5.34 の 1）。PC のアプリは受ける側: 「スマートフォンから写真を受ける」、Claude を呼ぶ所、
自分の鍵、外のサーバー、外の AI。「PC を探す」は出さない（PC が自分を見つけ、外のサーバーの欄を替えたため。12-08）。
スマートフォン（と画面を確かめる Web 版）は送る側: 「家の PC」（PC を探す、6 桁、繋いでいる PC）、外のサーバー、
Claude を呼ぶ所、自分の鍵、外の AI。家の PC の欄（home_url、home_invite）と外のサーバーの欄（server_url、invite）は別に持つ。
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import flet as ft

from seed import client, local
from seed.app import capture, consent, hold_link, home_pc, pc_rows, theme
from seed.app.strings import PRIVACY_URL, error_text

if TYPE_CHECKING:
    from .main import App

log = logging.getLogger("seed.app.settings_form")

KEY_MIN, KEY_MAX = 20, 400


async def open_page(app: App, url: str, status: ft.Text) -> bool:
    """頁をブラウザーで開く。開けない端末では、歯車と話すに URL を出す（hold_link.open_login と同じ形）。"""
    if await hold_link.launch(app, url):
        return True
    from seed.app.talk import say

    line = app.t("form_open_url", url=url)
    status.value = line
    say(app, line)
    app.page.update()
    return False


def route_choices(app: App) -> list[str]:
    """選べる読む所。手元の Claude Code は、この端末に claude がある時だけ。"""
    out = ["local"] if (capture.is_pc(app) and local.available() is not None) else []
    return [*out, "key", "server"]


def check(url: str, invite: str, key: str) -> list[str]:
    """入れた値の誤り（strings の鍵）。空の欄は「変えない」。"""
    bad = []
    if url and (not url.startswith(("http://", "https://")) or any(c.isspace() for c in url)):
        bad.append("server_url_bad")
    if key and (any(c.isspace() for c in key) or not KEY_MIN <= len(key) <= KEY_MAX):
        bad.append("talk_key_bad_shape")
    return bad


def wants_claim(app: App, url: str, code: str) -> bool:
    """この招待コードの欄の値は、パスキーの受け取りコードとして替えに行く物か（家のサーバーの 6 桁を待つ間は違う）。"""
    if not client.is_pickup(code) or app.state.get("invite_digits"):
        return False
    target = url.strip().rstrip("/") or app.settings.server
    return not client.known_home(target)


def claim_pickup(app: App, url: str, code: str, st=None) -> tuple[str, dict | Exception | None]:
    """受け取りコードを替える（網に出る。UI の外で呼ぶ）。

    ("ok", 答え) / ("keep", None)＝サーバーにパスキーが無いので、打った値を今まで通り招待コードにする /
    ("error", 例外)＝何も保存しない。
    預かり（/health の hold。設計書 §5.27 の 13）には、入り始めた時の乱数を添えて替える（hold_link.claim）。
    st は打った時の ID の設定（別の糸で走る間に ID を替えても、その ID の送り先と乱数で替える。検-121）。
    """
    st = st or app.settings
    server = url.strip().rstrip("/") or st.server
    # 預かりと覚えている間は、公開の seed の受け取りの口へ 8 桁を送らない（届かない間も。検-110）
    if hold_link.remembered(app, server, st):
        return hold_link.claim(app, server, code, st)
    if client.is_hold(server):
        hold_link.remember(app, server, st)
        return hold_link.claim(app, server, code, st)
    try:
        with client.Client(server, "", app.lang) as c:
            return "ok", c.claim(code)
    except client.ClientError as e:
        if e.word in ("server_not_found", "passkey_unavailable"):
            return "keep", None
        return "error", e


def pickup_line(app: App, got: dict) -> str:
    """入れた時の一文（呼び名と期限。token は出さない）。"""
    return app.t("pickup_in", name=str(got.get("name") or ""), expires=str(got.get("expires") or ""))


def apply(app: App, url: str, invite: str, key: str, read: str | None, home_code: str = "") -> None:
    """保存する。空の欄はそのまま（鍵と招待コードは、入れた時だけ替える）。

    url と invite は外のサーバー、home_code は家の PC の 6 桁（home_invite。外のサーバーの欄には触らない）。
    """
    s = app.settings
    url = url.strip().rstrip("/")
    if url and url != s.server_url:
        s.server_url = url
        client.forget_home(url)
        s.invite = ""  # 前のサーバーの token を新しい相手へ送らない（検-093）。同じ保存で打った物は下で入る
        hold_link.forget_other(app)  # 前の URL の「預かり」の覚えを消す（検-110）
    if invite.strip():
        s.invite = "".join(invite.split())
    if key.strip():
        s.anthropic_key = key.strip()
    if home_code.strip():
        s.home_invite = "".join(home_code.split())
    if read in ("local", "key", "server"):
        s.read = read
    s.save()
    for k in ("await_server", "await_invite", "await_key", "invite_digits", "home_asked", "direct_messages"):
        app.state.pop(k, None)


def open_form(app: App) -> None:
    t = app.t
    s = app.settings
    phone = home_pc.is_phone(app)  # 送る側（スマートフォン、画面を確かめる Web 版）か、受ける側（PC）か
    home_code = ft.TextField(  # 家の PC の 6 桁（home_invite）。スマートフォンだけ
        label=t("form_home_code"),
        hint_text=t("form_keep") if s.home_invite else t("form_invite_hint"),
        password=True,
        can_reveal_password=True,
        keyboard_type=ft.KeyboardType.NUMBER,
        autocorrect=False,
        dense=True,
    )
    home_line = theme.muted(t("form_home_now", url=s.home_url) if s.home_url else t("form_home_none"))
    url = ft.TextField(
        label=t("form_url"),
        value=s.server_url or "",
        keyboard_type=ft.KeyboardType.URL,
        autocorrect=False,
        dense=True,
    )
    invite = ft.TextField(
        label=t("form_invite"),
        hint_text=t("form_keep") if s.invite else t("form_invite_hint"),
        password=True,
        can_reveal_password=True,
        keyboard_type=ft.KeyboardType.NUMBER,
        autocorrect=False,
        dense=True,
    )
    key = ft.TextField(
        label=t("form_key"),
        hint_text=t("form_keep") if s.anthropic_key else t("form_key_hint"),
        password=True,
        can_reveal_password=True,
        autocorrect=False,
        dense=True,
    )
    choices = route_choices(app)
    from .talk import route  # 設定の札と同じく、今実際に使う所を選んでおく

    used = route(app) or s.read
    now = used if used in choices else ("server" if "server" in choices else choices[0])

    def label(c: str) -> str:
        """読む所の名。家の PC が決まっているスマートフォンでは、サーバーは家の PC（設計書 §5.34 の 2）。"""
        if c == "server" and phone and s.to_home:
            return t("set_read_home")
        return t(f"set_read_{c}", model=s.model)

    def choice(c: str) -> ft.Control:
        """丸と名。名は折り返す（Radio の label は折り返さず、スマートフォンの幅では枠の外へ出る）。"""

        def pick(e) -> None:
            read.value = c
            app.page.update()

        return ft.Row(
            [
                ft.Radio(value=c),
                ft.Container(ft.Text(label(c)), expand=True, on_click=pick),
            ],
            spacing=4,
        )

    read = ft.RadioGroup(
        value=now,
        content=ft.Column([choice(c) for c in choices], tight=True, spacing=0),
    )
    status = ft.Text("", size=13)

    async def find(e) -> None:
        """家の PC を探す。見つかれば home_url にだけ書く（外のサーバーの欄と読む所には触らない。設計書 §5.34 の 2）。"""
        status.value = t("form_finding")
        app.page.update()
        kind, got = await home_pc.find(app)
        if kind == "moved":  # 探す間に ID を替えた。替えた先の窓には触らない（検-121）
            return
        if kind == "found":
            home_line.value = t("form_home_now", url=got)
            home_code.hint_text = t("form_keep") if app.settings.home_invite else t("form_invite_hint")
            status.value = t("form_found")
        else:
            status.value = t("home_not_found")
        app.page.update()

    def close(e=None) -> None:
        app.page.pop_dialog()

    async def closed() -> None:
        """窓を閉じ、閉じ終わってから戻る。この後に画面を作り直す（先に作り直すと窓が残る。App.close_dialogs）。"""
        await app.close_dialogs(upto=dialog)  # dialog は下で作る歯車の窓

    async def save_claim(typed: str, url_v: str, key_v: str, read_v: str | None, home_v: str = "") -> None:
        st = app.settings
        kind, got = await asyncio.to_thread(claim_pickup, hold_link.Pinned(app, st), url_v, typed)
        if (
            app.settings is not st
        ):  # 待つ間に ID を替えた: token は打った時の ID に置き、画面には触らない（検-121）
            if kind == "ok" and url_v.strip().rstrip("/") in (
                "",
                st.server_url,
            ):  # 送り先を替えていない時だけ
                hold_link.fresh(app, st)  # その間に同じ置き場へ書かれた物を、古い st で消さない
                st.invite = got["token"]
                if home_v.strip():  # 同じ保存で打った家の PC の 6 桁も、打った時の ID に
                    st.home_invite = "".join(home_v.split())
                hold_link.save_pinned(app, st)  # 戻った窓の設定にも置く（A → B → A。後の保存で消さない）
            return
        if kind == "error":
            status.value = error_text(got, app.lang, server=url_v or app.settings.server)
            app.page.update()
            return
        apply(app, url_v, got["token"] if kind == "ok" else typed, key_v, read_v, home_v)
        key.value = ""
        await closed()
        if home_v.strip():
            app.page.run_task(home_pc.fetch, app)  # 家の PC の畑の並びを聞いて覚える
        app.toast(pickup_line(app, got) if kind == "ok" else t("form_saved"))
        app.refresh()
        if kind == "ok" and hold_link.on_hold(
            app
        ):  # 入り直しが通った: 残っている写真を一度送り直す（検-110）
            app.page.run_task(hold_link.resend, app)

    async def save(e) -> None:
        bad = check(url.value or "", invite.value or "", key.value or "")
        if bad:
            status.value = "\n".join(t(b) for b in bad)
            app.page.update()
            return
        home_v = home_code.value or ""
        home_code.value = ""  # 値を部品に残さない
        if wants_claim(app, url.value or "", invite.value or ""):
            typed, url_v, key_v, read_v = invite.value or "", url.value or "", key.value or "", read.value
            invite.value = ""  # 値を部品に残さない（鍵は、替えが通ってから消す）
            status.value = t("form_claiming")
            app.page.update()
            app.page.run_task(save_claim, typed, url_v, key_v, read_v, home_v)
            return
        new_url = (url.value or "").strip().rstrip("/")
        changed = bool(new_url) and new_url != s.server_url
        apply(app, url.value or "", invite.value or "", key.value or "", read.value, home_v)
        invite.value = key.value = ""  # 値を部品に残さない
        await closed()
        app.toast(t("form_saved"))
        app.refresh()
        if home_v.strip():
            app.page.run_task(home_pc.fetch, app)  # 家の PC の畑の並びを聞いて覚える
        if changed:  # 新しいサーバーが預かりなら、入る頁を開く（設計書 §5.27 の 13）
            app.page.run_task(hold_link.server_changed, app)

    remover = (
        ft.Container()
    )  # 「鍵を外す」。消すと戻せないので、設定の札と同じく二度押し（一度目で「本当に外す」）

    def remove_key(e) -> None:
        if not isinstance(remover.content, ft.FilledButton):
            remover.content = ft.FilledButton(t("set_key_remove_sure"), on_click=remove_key)
            app.page.update()
            return
        s.anthropic_key = ""
        s.save()
        app.state.pop("direct_messages", None)
        key.hint_text = t("form_key_hint")
        status.value = t("talk_key_removed")
        remover.visible = False
        app.page.update()

    remover.content = ft.TextButton(t("form_key_remove"), on_click=remove_key)

    async def setup(e) -> None:  # 準備の画面（設計書 §5.19）。「今はしない」を押した後もここから開ける
        from seed.app import setup as setup_view

        await closed()  # 閉じ終わってから準備の画面へ
        await setup_view.open_setup(app)

    async def open_me(e) -> None:  # 預かりの本人の頁: 持ち出す・口座を消す（設計書 §5.30 の 3）
        url = hold_link.me_url(app)
        if not url:
            status.value = t("hold_me_not_https")
            app.page.update()
            return
        await open_page(app, url, status)

    async def login(e) -> None:  # 入る頁を開く。話すに URL を出して作り直すので、先に歯車を閉じ終える
        await closed()
        await hold_link.open_login(app)

    async def privacy(e) -> None:  # プライバシーの頁（設計書 §5.30 の 2）
        await open_page(app, PRIVACY_URL, status)

    # 外の AI に送ってよいかの答えと「取り消す」（設計書 §5.30 の 1）
    ai_box = ft.Column(spacing=4, tight=True)

    def ai_redraw() -> None:
        ai_box.controls = consent.rows(app, ai_redraw)
        app.page.update()

    ai_box.controls = consent.rows(app, ai_redraw)

    hold_rows: list[ft.Control] = (
        [
            ft.TextButton(t("hold_login_button"), on_click=login),
            ft.TextButton(t("form_hold_me"), icon=ft.Icons.MANAGE_ACCOUNTS_OUTLINED, on_click=open_me),
            theme.muted(t("form_hold_me_note")),
        ]
        if hold_link.on_hold(app)
        else []
    )
    # 外のサーバー（公開、一言、照会。家の PC が無いスマートフォンでは読みと話すも）
    server_rows: list[ft.Control] = [
        theme.subheading(t("form_server")),
        url,
        invite,
        *hold_rows,
        theme.muted(t("form_server_note")),
    ]
    read_rows: list[ft.Control] = [theme.subheading(t("form_read")), read]
    key_rows: list[ft.Control] = [
        theme.subheading(t("form_key_title")),
        key,
        *([remover] if s.anthropic_key else []),
    ]
    ai_rows: list[ft.Control] = [
        theme.subheading(t("form_ai_title")),
        ai_box,
        ft.TextButton(t("form_privacy"), icon=ft.Icons.PRIVACY_TIP_OUTLINED, on_click=privacy),
    ]
    body: list[ft.Control] = [ft.TextButton(t("form_setup"), icon=ft.Icons.CHECKLIST, on_click=setup)]
    if phone:  # 送る側: 家の PC、外のサーバー、Claude を呼ぶ所、自分の鍵、外の AI（設計書 §5.34 の 1）
        body += [
            theme.subheading(t("form_home")),
            ft.FilledTonalButton(t("set_find_home"), icon=ft.Icons.WIFI_FIND, on_click=find),
            home_line,
            home_code,
            theme.muted(t("form_home_note")),
            *server_rows,
            *read_rows,
            *key_rows,
            *ai_rows,
        ]
    else:  # 受ける側（PC）: スマートフォンから写真を受ける（と新しくする）、Claude を呼ぶ所、自分の鍵、外のサーバー、外の AI
        body += [*pc_rows.section(app), *read_rows, *key_rows, *server_rows, *ai_rows]
    body.append(status)
    dialog = ft.AlertDialog(
        title=ft.Text(t("nav_settings")),
        content=ft.Column(
            body,
            tight=True,
            spacing=10,
            width=min(420, theme.fit_width(getattr(app.page, "width", None)) - 48),
        ),
        actions=[
            ft.TextButton(t("form_close"), on_click=close),
            ft.FilledButton(t("form_save"), on_click=save),
        ],
        scrollable=True,
    )
    app.page.show_dialog(dialog)
