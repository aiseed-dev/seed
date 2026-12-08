# SPDX-License-Identifier: AGPL-3.0-or-later
"""アプリの始まり。`flet run src/seed/app/main.py` か `seed app` で開く。

アプリは PC 版とスマートフォン（iOS、Android）。本人のフォルダー（既定 ~/seed）を読む（設計書 §6）。
`seed app --web` は、この PC の中だけで、ブラウザで画面を確かめるための一人用。人ごとに分ける Web 版はやめた
（作者 2026-11-06「Web 版は、マニュアル的なものだけにする」）。

画面は二つ（話す /、写真 /photos）。道（route）で切り替える。準備の画面（/setup。設計書 §5.19）は、
開いた時に足りない物が在る時と、歯車の「準備を見直す」からだけ出る（上の端の印には並べない）。サーバーの管理は kagi の机の画面「人の出入り」から。
古い道（/observe、/records など）に来たら「話す」へ。
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import flet as ft

from seed import fields as fields_mod
from seed import handbook as handbook_mod
from seed import ids as ids_mod
from seed import lang
from seed import settings as settings_mod
from seed.app import capture, gallery, pc_rows, plugins, talk, theme
from seed.app.strings import s, set_handbook
from seed.cli import prepare
from seed.client import Client
from seed.records import Folder

log = logging.getLogger("seed.app")

MAX_PHOTOS = 6
LOOSE_KEYS = ("loose", "loose_told")  # 畑を替えても持ち越す state の鍵（talk.tell_loose）
PHOTO_EXTENSIONS = [
    "jpg",
    "jpeg",
    "png",
    "heic",
    "heif",
    "JPG",
    "JPEG",
    "PNG",
    "HEIC",
    "HEIF",
]  # HEIC は拒む理由を言うため
# 「写真を足す」で選べる物: 写真、動画（作者 11-07「動画は単独でいれることもあるので、mp4に対応して」）、zip
PICK_EXTENSIONS = PHOTO_EXTENSIONS + [x for e in ("mp4", "mov", "m4v", "zip") for x in (e, e.upper())]


@dataclass
class Screen:
    route: str
    word: str
    icon: ft.IconData
    build: Callable[[App], ft.View]
    title: dict[str, str] | None = None  # プラグインの画面は、言葉の鍵ではなくこの名を使う


SCREENS = [
    Screen("/", "nav_talk", ft.Icons.CHAT_BUBBLE_OUTLINE, talk.view),
    Screen("/photos", "nav_photos", ft.Icons.PHOTO_LIBRARY_OUTLINED, gallery.view),
]


SETUP_ROUTE = "/setup"  # 準備の画面（setup.ROUTE と同じ）
DEVICE_INFO_WAIT_S = 5  # 端末の言語を待つ秒（開く時に一度だけ）

NAV_BUTTON = 48  # 上の端の印一つの幅（スマートフォンの既定。PC は 40 で、少し余る）
NAV_FIXED = 3  # 必ず置く印: 歯車、フォルダー、ID の丸い印（設計書 §5.28）


def nav_fit(page_width: float | None, screens: int) -> int:
    """上の端に印で並べる画面の数。歯車とフォルダーと ID の三つは必ず置き、入らない画面は「…」の一覧に回す。

    幅を知らない時と、全部が入る時は全部。題の分は取らない（今の見た目のまま。入らない時だけ畳む）。
    """
    if not page_width:
        return screens
    room = int((page_width - 16) // NAV_BUTTON) - NAV_FIXED  # 16 は右の端の余白
    if room >= screens:
        return screens
    return max(1, room - 1)  # 一つ分は「…」に


class FieldApp:
    """プロジェクト全体の時に、畑一つ分として部品を作るための app。folder だけ替え、ほかは元の app の物。"""

    def __init__(self, app: App, folder: Folder) -> None:
        object.__setattr__(self, "_app", app)
        object.__setattr__(self, "folder", folder)

    whole = False  # 畑一つ分

    @property
    def field_name(self) -> str:
        return self.folder.root.name

    def __getattr__(self, name: str):
        return getattr(self._app, name)

    def __setattr__(self, name: str, value) -> None:
        setattr(self._app, name, value)


class App:
    """一つの窓の状態。"""

    def __init__(self, page: ft.Page, folder: str | None = None, device_lang: str | None = None) -> None:
        self.page = page
        # スマートフォンの端末の言語（device_language で取った物）。PC は None で、seed.toml と OS の言語のまま
        self.device_lang = device_lang
        got, pick = fields_mod.locate(None, folder)  # 畑の一覧の current も見る（記録の形 §19）
        if pick is not None:  # 畑のフォルダー（今いる所か、渡された物）
            base = Path(got).expanduser() if got else settings_mod.default_folder()
            got = str(base / settings_mod.FIELDS_DIR / pick)
        folder = got
        # この窓の ID（設計書 §5.28）。開く記録を持つ ID で、どの ID の物でもなければ今の ID。秘密と畑の一覧は、
        # ids.toml の今の ID でなく、これから引く（ほかの窓や命令が今の ID を替えても、この記録の秘密のまま。検-120）
        here = fields_mod.split_field(folder)[0] if folder else settings_mod.default_folder()
        self.ident: str = ids_mod.ident_for(here)
        self.index: dict | None = None
        self.picker = ft.FilePicker()  # 参照を持っておく（無いと外される）
        # 写真ライブラリーから選ぶ拡張の口（スマートフォン）。FilePicker と同じく、page の在るここで作って持つ
        self.media_pick = None
        if capture.library_available(page):
            self.media_pick = capture.media_pick().MediaPick()
        # 準備の画面の状態（setup.py）: needs（足りない物）、checking、busy、login（子）、note。畑を替えても残す
        self.ready: dict = {"needs": [], "checking": False, "busy": None, "login": None, "note": ""}
        # 歯車の PC の行（pc_rows.py）: seed home の子と、新しくするの状態。畑を替えても残す（子はプロジェクトの根で立てる）
        self.pc: dict = pc_rows.new_state()
        # ID ごとに、この窓で最後に開いていた記録（戻った時に開く。畑の一覧の current は替えない。検-123 の確かめ直し）
        self.back: dict[str, str] = {}
        self.opened: str | None = None  # open_folder に渡したフォルダー
        self.open_folder(folder)

    def _gone(self) -> bool:
        """この窓の ID が、ほかの窓か命令で一覧から外されたか（一覧が読めない時は知れないので偽）。"""
        if not self.ident:
            return False
        got = ids_mod.load_ids()
        return not got.broken and got.get(self.ident) is None

    def open_folder(self, folder: str | None) -> None:
        """記録のフォルダーを開く（設定を読み、手引きを写す）。畑を切り替えた時も呼ぶ。

        この窓の ID が外されていたら、渡されたフォルダー（外した ID の記録）でなく、はじめの ID で開き直し、一言出す
        （外した ID の置き場に秘密をまた作らず、丸い印の名と開いている記録をずらさない。検-123 の確かめ直し）。
        """
        if self._gone():
            first = ids_mod.load_ids().first
            self.ident = first.id if first is not None else ""
            folder = self._return_to(self.ident)
            self.index = (
                None  # 外した ID の物は持ち越さない（この窓の間の物は、記録が替わるので下で空になる）
            )
            if self.pc.get("home") is not None:  # 外した ID の秘密で立てた家のサーバーの子は止める
                self.page.run_task(pc_rows.home_stop, self)
            self.toast(self.t("ids_gone"))
        self.opened = folder
        old = getattr(self, "state", {}).get("remote")
        if old is not None:  # 前の畑のリモートコントロールは止める
            old.stop()
        before = getattr(self, "project", None)
        carry = {k: v for k, v in getattr(self, "state", {}).items() if k in LOOSE_KEYS}
        project, pick = fields_mod.split_field(folder) if folder else (None, None)
        if project is None:  # 既定の記録のフォルダーも、この窓の ID の物（ほかの窓が今の ID を替えても）
            mine = ids_mod.record_folder(self.ident)
            project = mine if mine != settings_mod.default_folder() else None
        self.settings = settings_mod.load(
            str(project) if project else None, credentials=self.credentials_file
        )
        self.settings.pick = pick  # 畑のフォルダーを開いた時は、その畑（seed.toml の field は変えない）
        self.project: Path = self.settings.project
        self.fields: list[Folder] = [self.settings.field_folder(n) for n in self.settings.field_names]
        self.field_name: str | None = self.settings.current_field  # None はプロジェクト全体か、畑が一つ
        self.folder = self.settings.records
        if self.device_lang:
            # スマートフォンでは端末の言語を使う。スマートフォンには seed.toml の language を替える所が無く（設定の行も
            # 無く、ファイルはアプリの中）、そこに在るのは前の版が書いた既定の en だから。ここでは書かない
            self.settings.language = self.device_lang
        prepare(self.folder, self.settings.language)  # 手引きの写しと CLAUDE.md も（もうあれば触らない）
        self.handbook = handbook_mod.load(self.folder)  # 呼び名と読みの key（設計書 §5.21）
        set_handbook(self.handbook)
        self.lang = self.settings.language
        self.plugins = plugins.load(self.folder)
        self._plugins_stamp = plugins.stamp(self.folder)
        self.state: dict = {}  # この窓の間だけ残す物（やり取りに足した物、撮っている間の物）。畑が替われば空に
        if before == self.project:  # 畑に入っていない写真は、同じプロジェクトの中で畑を替えても二度言わない
            self.state.update(carry)

    @property
    def credentials_file(self) -> Path:
        """この窓の ID の秘密の置き場（SEED_CREDENTIALS が在ればそれ）。"""
        return ids_mod.credentials_file(self.ident)

    @property
    def fields_file(self) -> Path:
        """この窓の ID の畑の一覧（SEED_FIELDS が在ればそれ）。"""
        return ids_mod.fields_file(self.ident)

    # --- 畑（記録の形 §19。切り替えは「話す」の設定の札から）
    async def switch_field(self, name: str) -> None:
        """畑を切り替える: current を書き、設定とフォルダーを読み直して、今の画面を描き直す。"""
        try:
            folder = fields_mod.switch_field(name, self.fields_file)
        except fields_mod.FieldsUnreadable:  # 在る一覧が読めない。書かずに止め、画面に一言（落ちない）
            self.toast(self.t("fields_unreadable", path=self.fields_file))
            return
        self.open_folder(str(folder))
        await self.go(urlparse(self.page.route or "/").path or "/")

    @property
    def whole(self) -> bool:
        """畑が幾つもあるプロジェクトの全体を見ている（設計書 §5.12）。"""
        return bool(self.fields) and self.field_name is None

    def whole_parts(self) -> list[tuple[str, Folder]]:
        """プロジェクト全体で見出しごとに並べる物: 畑ごと、その後に根に在る記録（畑を選ぶ前にスマートフォンの根に
        入った物。設計書 §5.34 の 3）。根に観察が無ければ畑だけ。"""
        out = [(f.root.name, f) for f in self.fields]
        bulk = Path(self.settings.bulk).expanduser() if self.settings.bulk else None
        root = Folder(self.project, bulk=bulk)
        if root.list_observations():
            out.append((self.t("field_root"), root))
        return out

    def for_field(self, folder: Folder) -> FieldApp:
        return FieldApp(self, folder)

    async def choose_field(self, name: str) -> None:
        """プロジェクトの中の畑（空ならプロジェクト全体）を選ぶ: seed.toml の field を書き、開き直して描き直す。

        スマートフォンでは、家の PC の畑の並びにある名なら、ここに fields/<名>/ を置いてから選ぶ（設計書 §5.34 の 3）。
        """
        from seed.app import home_pc

        if not home_pc.ensure_field(self, name):
            return
        settings_mod.write_field(self.project, name)
        self.open_folder(str(self.project))
        await self.go(urlparse(self.page.route or "/").path or "/")

    async def open_other_folder(self, folder: str) -> None:
        """別のフォルダーを開く: 一覧に覚えて current にし、設定を読み直して、今の画面を描き直す。

        ほかの ID の記録のフォルダーは開かない（その ID の送り先へ、この ID の token を送らない。設計書 §5.28 の 3、5）。
        """
        got = ids_mod.load_ids()
        if got.items:
            try:
                ids_mod.check_folder(got, Path(folder).expanduser(), skip=self.ident or got.first_id)
            except ids_mod.FolderOverlap as ex:
                self.toast(self.t("ids_overlap_open", name=self.id_label(ex.other)))
                return
        try:
            fields_mod.remember_folder(folder, self.fields_file)
        except fields_mod.FieldsUnreadable:  # 在る一覧が読めない。書かずに止め、画面に一言（落ちない）
            self.toast(self.t("fields_unreadable", path=self.fields_file))
            return
        self.open_folder(folder)
        await self.go(urlparse(self.page.route or "/").path or "/")
        self.page.run_task(talk.tell_loose, self)

    async def pick_folder(self) -> None:
        """フォルダーを選ぶ窓を出し、選ばれたら開く（PC のアプリ）。"""
        got = await self.picker.get_directory_path()
        if got:
            await self.open_other_folder(got)

    # --- ID（設計書 §5.28。上の右の丸い印から替える）
    def reopen(self, ident: str | None = None) -> None:
        """ID ident（無ければ ids.toml の今の ID）の置き場で開き直す。その ID の畑の一覧の current、無ければその ID の
        記録のフォルダー。

        今いるフォルダー（seed.toml の在る所）は見ない（替えた ID のフォルダーを開くため）。
        前の ID の物（サーバーの索引、この窓の間の物）は持ち越さない。設定は新しく読むので、送り先と token もその ID の物。
        """
        if ident is None:
            now = ids_mod.load_ids().now
            ident = now.id if now is not None else ""
        if self.opened:  # 戻った時に開く（今の ID の物として。外された ID の物は覚えても使わない）
            self.back[self.ident] = self.opened
        self.ident = ident
        self.index = None
        self.open_folder(self._return_to(ident))  # 前のリモートコントロールもここで止める
        self.state = {}  # 同じプロジェクトでも持ち越さない

    def _return_to(self, ident: str) -> str | None:
        """ID ident で開く記録: この窓でその ID の時に開いていた物（今もその ID の物か、誰の物でもない時）、
        無ければその ID の畑の一覧の current（それも無ければ None で、その ID の記録のフォルダー）。"""
        got = ids_mod.load_ids()
        mine = self.back.get(ident) or (self.back.get("") if got.is_first(ident) else None)
        if mine:
            owner = ids_mod.owner_of(fields_mod.split_field(mine)[0], got)
            if owner is None or owner.id == ident or (not owner.id and got.is_first(ident)):
                return mine
        fl = fields_mod.load_fields(ids_mod.fields_file(ident))
        cur = fl.get(fl.current) if fl.current else None
        return str(cur.path) if cur else None

    async def close_dialogs(self, wait: float = 2.0, upto: ft.DialogControl | None = None) -> None:
        """開いている下の板と窓を閉じ、閉じ終わった（dismiss が返った）のを待つ。開き直す前と、窓を閉じて画面を
        作り直す前（保存の後、許しの答えの後など）に呼ぶ。

        板と窓は今の画面（view）の中で描かれ、閉じる時に要る物もそこに持つ。閉じ終わる前に画面を作り直すと、
        板が残ったままになり、後から閉じても消えない（ブラウザで、ID を足した後と、歯車で保存した後に窓が残った）。
        upto を渡すと、その窓（と、その上に出た一言の帯など）までを閉じ、下の窓は残す（写真の窓の上に出た許しの窓）。
        upto がもう閉じていれば何もしない。返らない時も wait 秒で先へ進む。
        """
        if upto is not None and not upto.open:
            return
        gone: list[asyncio.Event] = []
        while (d := self.page.pop_dialog()) is not None:
            ev = asyncio.Event()
            gone.append(ev)
            d.on_dismiss = _then_set(d.on_dismiss, ev)
            if d is upto:
                break
        if gone:
            try:
                await asyncio.wait_for(asyncio.gather(*(ev.wait() for ev in gone)), wait)
            except TimeoutError:
                log.info("close_dialogs: no dismiss in %ss", wait)

    async def _reopened(self, ident: str) -> None:
        await self.close_dialogs()  # 開いている ID を足す窓などは、作り直す前に閉じる
        # 前の ID の記録を受けている家のサーバーの子は止める（替えた先の歯車に、前の ID の子を出さない。検-123 の 5）
        if self.pc.get("home") is not None:
            await pc_rows.home_stop(self)
        self.reopen(ident)
        await self.go(urlparse(self.page.route or "/").path or "/")
        self.page.run_task(talk.tell_loose, self)

    def _claim_open(self) -> None:
        """今開いている記録が、どの ID の畑の一覧にも無ければ、この窓の ID の物として覚える（検-120 の 4、検-123 の 1）。

        --folder や今いるフォルダーで開いただけの記録を、重なりの確かめが知り、この ID に戻った時に開く様に。
        """
        try:
            ids_mod.claim(self.ident, self.project)
        except (fields_mod.FieldsUnreadable, OSError) as ex:  # 覚えられなくても替える（畑の一覧は書かない）
            log.info("claim: %s", type(ex).__name__)

    async def switch_id(self, ident: str) -> None:
        """ほかの ID に替える: ids.toml の current を書き、その ID の置き場で開き直す。"""
        self._claim_open()
        try:
            ids_mod.use(ident)
        except ids_mod.IdsUnreadable:  # 在る一覧が読めない。書かずに止め、画面に一言（落ちない）
            self.toast(self.t("ids_unreadable", path=ids_mod.ids_path()))
            return
        except KeyError:
            return
        await self._reopened(ident)

    async def add_id(self, name: str, folder: str | None = None) -> str | None:
        """ID を足して、その ID で開き直す。足せなければ、画面に出す一言を返す（足せたら None）。"""
        name = name.strip() or self.t("ids_unnamed", n=max(2, len(ids_mod.load_ids().items) + 1))
        if not ids_mod.load_ids().broken:
            await asyncio.to_thread(self._claim_open)
        try:
            it = await asyncio.to_thread(ids_mod.add, name, folder, "")
        except ids_mod.IdsUnreadable:
            return self.t("ids_unreadable", path=ids_mod.ids_path())
        except ids_mod.FolderOverlap as ex:
            return self.t("ids_overlap", name=self.id_label(ex.other))
        except OSError as ex:
            return self.t("ids_add_failed", why=type(ex).__name__)
        await self._reopened(it.id)
        return None

    async def remove_id(self, ident: str) -> None:
        """この端末から外す: 秘密を消して一覧から外し（記録のフォルダーは残す）、この窓の ID なら初めの ID で開き直す。"""
        try:
            ids_mod.remove(ident)
        except ids_mod.IdsUnreadable:
            self.toast(self.t("ids_unreadable", path=ids_mod.ids_path()))
            return
        except (KeyError, ValueError):
            return
        except OSError as ex:  # 秘密のファイルを消せない。一覧はそのまま（検-123 の 2）
            self.toast(self.t("ids_remove_failed", why=type(ex).__name__))
            return
        if ident == self.ident:
            first = ids_mod.load_ids().first
            await self._reopened(first.id if first is not None else "")
        self.toast(self.t("ids_removed"))

    def id_label(self, it: ids_mod.Ident | None) -> str:
        """見せる ID の名。名の無い初めの ID は「はじめの ID」。"""
        if it is None:
            return self.t("ids_first")
        if it.name:
            return it.name
        got = ids_mod.load_ids()
        return self.t("ids_first") if not got.items or got.is_first(it.id) else it.id

    def show_ids(self, e=None) -> None:
        from seed.app import cards

        self.page.show_dialog(cards.id_sheet(self))

    @property
    def ident_now(self) -> ids_mod.Ident | None:
        """この窓の ID（一覧が無ければ None＝はじめの ID）。"""
        got = ids_mod.load_ids()
        return got.get(self.ident) or (got.first if not self.ident else None)

    def id_badge(self) -> ft.Control:
        """上の右の丸い印。この窓の ID の名の頭の字。一覧が読めない時は「!」（はじめの ID で開いている事を出す。
        スマートフォンには標準エラーが無いので。検-123 の 4）。"""
        got = ids_mod.load_ids()
        if got.broken:
            return ft.IconButton(
                icon=ft.CircleAvatar(
                    content=ft.Text("!", size=14, color=ft.Colors.ON_ERROR),
                    bgcolor=ft.Colors.ERROR,
                    radius=14,
                ),
                tooltip=self.t("ids_badge_broken"),
                on_click=self.show_ids,
            )
        label = self.id_label(self.ident_now)
        return ft.IconButton(
            icon=ft.CircleAvatar(content=ft.Text(label[:1].upper() or "?", size=14), radius=14),
            tooltip=self.t("ids_badge", name=label),
            on_click=self.show_ids,
        )

    # --- スマートフォンから使う（Claude Code の Remote Control。remote.py）
    async def remote_start(self) -> None:
        """この畑のフォルダーで立てる。立つまで 1 秒ごとに札を描き直す（最大 60 秒）。"""
        from seed import remote

        old = self.state.pop("remote", None)
        if old is not None:
            old.stop()
        name = self.place_name
        self.state["remote_name"] = name
        self.state["remote"] = await asyncio.to_thread(remote.Remote.start, self.folder.root, name)
        self.refresh()
        self.remote_poll = asyncio.create_task(self._remote_poll(self.state["remote"]))

    async def _remote_poll(self, r) -> None:
        for _ in range(60):
            await asyncio.sleep(1)
            if self.state.get("remote") is not r:
                return
            self.refresh()
            if r.state != "starting":  # asking は人の「はい」を待つ。押されたらまた回す
                return

    async def remote_yes(self) -> None:
        r = self.state.get("remote")
        if r is not None:
            r.answer_yes()
            self.refresh()
            self.remote_poll = asyncio.create_task(self._remote_poll(r))

    async def remote_stop(self) -> None:
        r = self.state.pop("remote", None)
        if r is not None:
            await asyncio.to_thread(r.stop)
        self.refresh()

    # --- 文と道
    def t(self, word: str, **kw) -> str:
        return s(word, self.lang, **kw)

    @property
    def folder_label(self) -> str:
        home = Path.home()
        root = self.folder.root
        return f"~/{root.relative_to(home).as_posix()}" if root.is_relative_to(home) else str(root)

    @property
    def project_name(self) -> str:
        """プロジェクトフォルダーの名: 一覧にある畑の名、無ければフォルダーの名。"""
        name = fields_mod.name_of(
            fields_mod.load_fields(self.fields_file), self.project
        )  # 一覧に無ければ current に倒れない
        return name or self.project.name

    @property
    def place_name(self) -> str:
        """上の端の名: 畑を選んでいれば「<プロジェクト> / <畑>」、それ以外は「<プロジェクト>」。"""
        if self.fields and self.field_name:
            return f"{self.project_name} / {self.field_name}"
        return self.project_name

    def show_settings(self, e=None) -> None:
        """設定のフォーム（PC と繋ぐ、読む所、自分の鍵）。Claude に繋がっていなくても開ける。"""
        from seed.app import settings_form

        settings_form.open_form(self)

    def show_projects(self, e=None) -> None:
        from seed.app import cards, home_pc  # cards は main を読むので、使う時に取る

        sheet = cards.project_sheet(self)
        self.page.show_dialog(sheet)
        if home_pc.is_phone(self) and self.settings.to_home and self.settings.home_invite:
            # 家の PC に畑の並びを聞き直す（網が無ければ前に受けた並びのまま。設計書 §5.34 の 3）
            self.page.run_task(home_pc.refresh_sheet, self, sheet, cards.project_sheet)

    def screens(self) -> list[Screen]:
        """切り替えの並び。話す、写真、同梱のプラグイン、本人のプラグイン。"""
        return SCREENS + [
            Screen(p.route, p.name, p.icon, self._plugin_builder(p), p.title) for p in self.plugins
        ]

    def screen_name(self, sc: Screen) -> str:
        if sc.title is not None:
            return sc.title.get(self.lang) or sc.title.get("en") or next(iter(sc.title.values()))
        return self.t(sc.word)

    def _plugin_builder(self, p: plugins.Plugin) -> Callable[[App], ft.View]:
        def build(app: App) -> ft.View:
            try:
                controls = p.build(app)
            except Exception as ex:
                log.exception("プラグインが動かない: %s", p.name)
                controls = [theme.muted(app.t("plugin_failed", name=p.name, detail=type(ex).__name__))]
            return app.view(p.route, controls)

        return build

    def view(self, route: str, controls: list[ft.Control]) -> ft.View:
        """縦に流れる画面（写真、撮る）。"""
        return self.frame(route, None, controls)

    def frame(self, route: str, body: ft.Control | None, controls: list[ft.Control] | None = None) -> ft.View:
        """画面の枠。上の端に、名と、画面を切り替える小さな印。body は本文（「話す」のやり取りと入力）。"""
        screens = self.screens()
        idx = next((i for i, sc in enumerate(screens) if sc.route == route), 0)
        if body is None:
            self._body = theme.page_column(controls or [], getattr(self.page, "width", None))
        else:
            self._body = ft.Container(
                content=body,
                width=theme.fit_width(getattr(self.page, "width", None)),
                padding=ft.Padding.symmetric(horizontal=16, vertical=8),
                expand=True,
            )
        self.page.on_resize = self._fit
        fit = self._nav_fit = nav_fit(getattr(self.page, "width", None), len(screens))
        shown, more = screens[:fit], screens[fit:]
        actions: list[ft.Control] = [
            ft.IconButton(
                ft.Icons.SETTINGS_OUTLINED,
                tooltip=self.t("nav_settings"),
                on_click=self.show_settings,
            ),
            ft.IconButton(
                ft.Icons.FOLDER_OPEN_OUTLINED,
                tooltip=self.t("project_switch"),
                on_click=self.show_projects,
            ),
        ] + [
            ft.IconButton(
                sc.icon,
                tooltip=self.screen_name(sc),
                selected=i == idx,
                icon_color=ft.Colors.PRIMARY if i == idx else None,
                on_click=self._nav_to(sc.route),
            )
            for i, sc in enumerate(shown)
        ]
        if more:  # 入らない画面の印は「…」の一覧に（本人のプラグインが増えても右へはみ出さない）
            actions.append(
                ft.PopupMenuButton(
                    icon=ft.Icons.MORE_HORIZ,
                    icon_color=ft.Colors.PRIMARY if idx >= fit else None,
                    tooltip=self.t("nav_more"),
                    items=[
                        ft.PopupMenuItem(
                            content=self.screen_name(sc),
                            icon=sc.icon,
                            checked=fit + i == idx,
                            on_click=self._nav_to(sc.route),
                        )
                        for i, sc in enumerate(more)
                    ],
                )
            )
        actions.append(self.id_badge())  # 上の右の端（スマートフォンの Chrome のアカウントの印と同じ所）
        return ft.View(
            route=route,
            appbar=ft.AppBar(
                title=ft.Text(f"{self.place_name} — {self.screen_name(screens[idx])}"),
                actions=actions,
            ),
            controls=[self._body],
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            padding=0,
        )

    def _fit(self, e=None) -> None:
        """窓の幅が変わったら、画面を作り直さずに幅だけを直す（撮っている間も部品を外さない）。

        上の端に入る画面の印の数が変わる時だけは、作り直す（入らない印を「…」へ回す、戻す）。
        """
        if nav_fit(getattr(self.page, "width", None), len(self.screens())) != getattr(self, "_nav_fit", None):
            self.refresh()
            return
        body = getattr(self, "_body", None)
        if body is not None:
            body.width = theme.fit_width(getattr(self.page, "width", None))
            self.page.update()

    def reload_plugins(self) -> None:
        """話す間に Claude Code が <フォルダー>/plugins/ に書いた物を、開き直さずに拾う。"""
        now = plugins.stamp(self.folder)
        if now != self._plugins_stamp:
            self._plugins_stamp = now
            self.plugins = plugins.load(self.folder)

    def route_change(self, e=None, path: str | None = None) -> None:
        if self._gone():  # ほかの窓がこの窓の ID を外した（描く前に、はじめの ID で開き直す）
            self.open_folder(None)
        self.reload_plugins()
        path = path or urlparse(self.page.route or "/").path or "/"
        sc = next((sc for sc in self.screens() if sc.route == path), SCREENS[0])  # 知らない道は「話す」へ
        try:
            if path == SETUP_ROUTE:
                from seed.app import setup

                view = setup.view(self)
            else:
                view = sc.build(self)
        except Exception:
            log.exception("画面を作れない: %s", path)
            raise
        self.page.views.clear()
        self.page.views.append(view)
        self.page.update()
        log.debug("route: %s → %s", path, sc.route)

    def refresh(self) -> None:
        self.route_change()

    def locale_change(self, e: ft.LocaleChangeEvent) -> None:
        """アプリを開いている間に端末の言語が替わった（スマートフォン）。表示とこれからの読みの言語を替えて描き直す。"""
        got = lang.from_locales(e.locales)
        if not got or got == self.device_lang:
            return
        self.device_lang = got
        self.settings.language = self.lang = got
        self.refresh()

    async def go(self, route: str) -> None:
        if urlparse(self.page.route or "/").path != route:
            await self.page.push_route(route)
        # ブラウザでは push_route の後の on_route_change が来ないことがあるので、ここでも作る
        self.route_change(path=route)

    def _nav_to(self, route: str):
        async def h(e) -> None:
            await self.go(route)

        return h

    def toast(self, text: str) -> None:
        self.page.show_dialog(ft.SnackBar(ft.Text(text)))

    # --- サーバー
    def client(self, settings: settings_mod.Settings | None = None, reader: bool = False) -> Client:
        """今の設定のサーバーへの Client。settings を渡すと、その設定の送り先と token で（送り始めに持った物。
        送る間に ID を替えても、前の ID の物を新しい送り先へ、新しい token で送らない。設計書 §5.28 の 5）。

        reader なら、写真の読みと話すと動画の送り先（家の PC が決まっていればその PC と、その PC の招待コード。
        設計書 §5.34 の 2）。家の PC が無ければ外のサーバー（預かり §5.27 なら預かり）へ、今まで通り。
        """
        st = settings or self.settings
        if reader and st.to_home:
            return Client(st.reader, st.token, self.lang, invite=st.reader_invite)
        return Client(st.server, st.token, self.lang, invite=st.invite)

    async def call(self, method: str, *args):
        """Client のメソッドを別の糸で呼ぶ（画面を止めない）。"""

        st = self.settings  # 呼んだ時の ID の送り先と token（待つ間に ID を替えても。検-121）

        def work():
            with self.client(st) as c:
                return getattr(c, method)(*args)

        return await asyncio.to_thread(work)

    async def load_index(self, force: bool = False) -> dict:
        if self.index is None or force:
            self.index = await self.call("index")
        return self.index

    # --- 写真を選ぶ
    async def pick_photos(self) -> list[Path]:
        """写真・動画・zip を選び、その道を返す。道が無い（ブラウザで開いた）物は使えない。

        数は絞らない（多い写真は bundle.photo_groups が 6 枚ずつの観察に分ける）。
        """
        files = await self.picker.pick_files(
            dialog_title=self.t("choose_photos"),
            allow_multiple=True,
            file_type=ft.FilePickerFileType.CUSTOM,
            allowed_extensions=PICK_EXTENSIONS,
        )
        if not files:
            return []
        paths = [Path(f.path) for f in files if f.path]
        if not paths:
            self.toast(self.t("pc_only"))
        return paths

    async def pick_library(self) -> list[Path]:
        """スマートフォンの写真ライブラリーから写真と動画を選び、その道を返す（capture.library_available の時）。

        拡張 seed_media_pick が端末の一時の場所（seed-pick/）に写した物の道。数は一度の観察の数（bundle.GROUP）まで。
        写しは入れ終わったら talk.add_library が消す。
        """
        from seed import bundle

        mod = capture.media_pick()
        if mod is None:
            return []
        if self.media_pick is None:
            self.media_pick = mod.MediaPick()
        got = await self.media_pick.pick(max=bundle.GROUP)
        log.info("library: %s", [(x.get("kind"), x.get("original")) for x in got])
        return [Path(x["path"]) for x in got if x.get("path")]


def _then_set(handler, ev: asyncio.Event):
    """dismiss の受け手: ev を立ててから、前の受け手（Flet が板を一覧から外す物）を呼ぶ。"""

    async def h(e) -> None:
        ev.set()
        if handler is not None:
            got = handler(e)
            if inspect.isawaitable(got):
                await got

    return h


async def device_language(page: ft.Page) -> str | None:
    """スマートフォンのアプリの端末の言語（'ja' など）。PC と Web 版、取れない時は None。

    スマートフォンでは Python に LANG などが無く、lang.os_language が何も返さない。Flet の端末の情報
    （get_device_info の locales。Flutter の PlatformDispatcher.locales）の初めの言語を使う。
    """
    if getattr(page, "web", False) or getattr(page, "platform", None) not in capture.MOBILE:
        return None
    try:
        info = await asyncio.wait_for(page.get_device_info(), DEVICE_INFO_WAIT_S)
    except Exception as ex:  # noqa: BLE001  取れなければ今まで通り（seed.toml と OS の言語）
        log.info("device language: %s", ex)
        return None
    return lang.from_locales(getattr(info, "locales", None))


async def home_start(app: App) -> None:
    """開いた時に一度: server_url が家の PC だった古い形を移し（網が無ければ次に開いた時）、スマートフォンで家の PC が
    決まっていれば畑の並びを聞いて覚える（網が無い畑で選べる様に）。設計書 §5.34 の 2、3。"""
    from seed.app import home_pc

    if await home_pc.migrate(app):
        app.refresh()
    await home_pc.fetch(app)


def make_main(folder: str | None = None) -> Callable[[ft.Page], object]:
    async def main(page: ft.Page) -> None:
        page.title = "seed"
        theme.apply(page)
        log.info("session: web=%s route=%s", page.web, page.route)
        device = await device_language(page)
        app = App(page, folder, device_lang=device)
        page.on_route_change = app.route_change
        if device:
            page.on_locale_change = app.locale_change
        from seed.app import setup

        if urlparse(page.route or "/").path == SETUP_ROUTE:  # 道で /setup を開いた（ブラウザで確かめる時）
            await setup.check(app)
            app.route_change()
        elif await setup.first(app):  # 足りない物が在る時だけ、話すの前に準備の画面
            await app.go(SETUP_ROUTE)
        else:
            app.route_change()
        page.run_task(talk.tell_loose, app)  # 畑に入っていない写真を後ろで探す（設計書 §5.17）
        page.run_task(home_start, app)  # 家の PC の古い形を移し、畑の並びを聞く（設計書 §5.34）
        # 「アプリを開いたら始める」（PC のアプリだけ。設計書 §5.19）
        if app.settings.home_start == pc_rows.AUTO:
            page.run_task(pc_rows.auto_start, app)

    return main


main = make_main()


def run(
    web: bool = False, folder: str | None = None, port: int = 0, serve: bool = False, host: str = "127.0.0.1"
) -> None:
    """PC 版は窓で開く。web はこの PC のブラウザで開く（画面の確かめ用、一人用）。serve（Web 版）はやめた。

    host を渡さないと、Flet の Web は全部の番地（0.0.0.0 と ::）で待つ。画面に門は無いので、既定は 127.0.0.1（検-037）。
    窓の PC 版は Flet が中で繋ぐので、host は効かない。"""
    if serve:
        print(s("web_serve_gone", lang.default_language(None)))
        return
    view = ft.AppView.WEB_BROWSER if web else ft.AppView.FLET_APP
    ft.run(make_main(folder), view=view, port=port, host=host)


if __name__ == "__main__":
    ft.run(main)
