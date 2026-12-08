# SPDX-License-Identifier: AGPL-3.0-or-later
"""家の PC（seed home。設計書 §5.13、§5.34）の、スマートフォンのアプリの側。

家の PC への繋ぎは、外のサーバー（server_url、invite）と別の欄に持つ: seed.toml の home_url と、credentials の
home_invite。「PC を探す」と 6 桁はこの二つだけを書き、外のサーバーと読む所（read）には触らない。
ここでは、探す、古い形（server_url が家の PC だった）を移す、PC の畑の並びを聞いて覚える（網が無い畑でも選べる様に、
プロジェクトの home-fields.json に。畑の名だけで秘密ではない）。畑を作るのは PC だけ（記録の本物が PC に在るため）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

from seed import client
from seed import settings as settings_mod
from seed.app import capture, pc_rows

if TYPE_CHECKING:
    from .main import App

log = logging.getLogger("seed.app.home_pc")

FIELDS_FILE = "home-fields.json"  # 前に受けた家の PC の畑の並び（プロジェクトの根。seed.toml の横）
NAME_MAX = 200


def is_phone(app: App) -> bool:
    """送る側（スマートフォン）の形で出すか。PC のアプリ（と PC の画面の見本）でなければ。

    Web 版（この PC のブラウザで画面を確かめる物）は、スマートフォンの画面の確かめに使うので、こちら。
    """
    return not pc_rows.shown(app)


def name_ok(name: str) -> bool:
    """スマートフォンに作ってよい畑の名か（PC から来た名でも、道の外を指す物と見えない字は使わない）。"""
    return (
        bool(name)
        and len(name) <= NAME_MAX
        and name not in (".", "..")
        and not name.startswith(".")
        and "/" not in name
        and "\\" not in name
        and all(c.isprintable() for c in name)
    )


# ---------------------------------------------------------------- 探す


async def find(app: App) -> tuple[str, str | None]:
    """同じ Wi-Fi の家の PC を探し、見つかれば home_url に書く（前と違う PC なら home_invite は空に）。

    ("found", URL) / ("none", None) / ("moved", None)＝探す間に ID を替えた（替えた先の設定には何も書かない。
    押した ID で探し直せる。検-121）。server_url、invite、invite_url、read には触らない（設計書 §5.34 の 2）。
    """
    from seed import discover

    st = app.settings
    url = await asyncio.to_thread(discover.find_home)
    if app.settings is not st:
        return "moved", None
    if not url:
        return "none", None
    st.set_home(url)
    st.save()
    client.forget_home(st.home_url)
    app.state.pop("direct_messages", None)
    return "found", st.home_url


def put_code(app: App, code: str) -> None:
    """家の PC の 6 桁を home_invite に置いて保存する（空白は除く）。値はやり取りにもログにも出さない。"""
    app.settings.home_invite = "".join(code.split())
    app.settings.save()
    app.state.pop("direct_messages", None)


# ---------------------------------------------------------------- 古い形を移す


async def migrate(app: App) -> bool:
    """開いた時に一度: server_url の相手が家のサーバー（/health の home）なら、home_url と home_invite に移し、
    server_url を既定に戻す（設計書 §5.34 の 2）。PC のアプリでは移さずに戻すだけ（PC は家の PC へ送らない）。

    網が無くて聞けない時は何もしない（次に開いた時に聞く）。聞く間に ID を替えた時も何もしない（次に開いた時に）。
    """
    st = app.settings
    url = st.server_url.strip().rstrip("/")
    if (
        not url
        or url == settings_mod.DEFAULT_SERVER
        or st.override_url
        or os.environ.get(settings_mod.ENV_SERVER)
    ):
        return False
    if not await asyncio.to_thread(client.is_home, url):
        return False
    if app.settings is not st:
        return False
    settings_mod.move_home(st, keep=not capture.is_pc(app))
    st.save()
    app.state.pop("home_asked", None)
    app.state.pop("direct_messages", None)
    log.info("home: moved the PC's URL out of server_url")
    return True


# ---------------------------------------------------------------- 畑の並び


def remembered(app: App) -> list[str]:
    """前に受けた、今の家の PC の畑の並び（網に出ない）。別の PC の物と読めない物は空。"""
    st = app.settings
    try:
        data = json.loads((st.project / FIELDS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    want = st.home_url.strip().rstrip("/")
    if not isinstance(data, dict) or str(data.get("url") or "").rstrip("/") != want:
        return []
    return [n for n in data.get("fields") or [] if isinstance(n, str) and name_ok(n)]


def remember(project: Path, url: str, names: list[str], current: str) -> None:
    """受けた並びをプロジェクトに書く（同じなら触らない）。"""
    path = Path(project) / FIELDS_FILE
    text = json.dumps({"url": url, "fields": names, "current": current}, ensure_ascii=False, indent=1) + "\n"
    try:
        if path.read_text(encoding="utf-8") == text:
            return
    except (OSError, UnicodeDecodeError):
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _ask(st: settings_mod.Settings) -> dict:
    with client.Client(st.reader, st.token, st.language, invite=st.reader_invite) as c:
        return c.fields()


async def fetch(app: App) -> list[str] | None:
    """家の PC に畑の並びを聞き、覚える。聞けなかった時（網が無い、招待コードが違う）は None で、覚えはそのまま。

    待つ間に ID を替えても、聞いた ID のプロジェクトに覚える（その ID の送り先と招待コードで聞いた物。検-121）。
    """
    st = app.settings
    if not (is_phone(app) and st.to_home and st.home_invite):
        return None
    try:
        got = await asyncio.to_thread(_ask, st)
    except client.ClientError as ex:
        log.info("home fields: %s", ex.word)
        return None
    names = [n for n in got["fields"] if name_ok(n)]
    cur = got["current"] if got["current"] in names else ""
    try:
        await asyncio.to_thread(remember, st.project, st.home_url.strip().rstrip("/"), names, cur)
    except OSError as ex:
        log.info("home fields: %s", type(ex).__name__)
    return names


def panel_names(app: App) -> list[str]:
    """上の端のフォルダーの板に出す畑の名（スマートフォンで家の PC が決まっている時）。PC の並びと、
    スマートフォンに在る畑（前に選んだ物）を合わせて名の順。それ以外は空（今の形のまま app.fields）。"""
    if not (is_phone(app) and app.settings.home_url.strip()):
        return []
    return sorted({*remembered(app), *app.settings.field_names})


def ensure_field(app: App, name: str) -> bool:
    """選んだ畑のフォルダー fields/<名>/ をスマートフォンに置く（PC の並びに在る名だけ）。置けたか、もう在るか。"""
    st = app.settings
    if not name or name in st.field_names:
        return True
    if not name_ok(name) or name not in remembered(app):
        return False
    (st.project / settings_mod.FIELDS_DIR / name).mkdir(parents=True, exist_ok=True)
    return True


async def refresh_sheet(app: App, sheet, build) -> None:
    """板を開いた時に並びを聞き直し、変わっていて板がまだ開いていれば、中身を作り直す。"""
    before = panel_names(app)
    if await fetch(app) is None:
        return
    if panel_names(app) != before and getattr(sheet, "open", False):
        sheet.content = build(app).content
        app.page.update()
