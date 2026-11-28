# SPDX-License-Identifier: AGPL-3.0-or-later
"""預かり（seed hold。設計書 §5.27）へ送る、アプリの側。

預かりは /health の hold で見分ける（client.is_hold。家のサーバーの home と同じ一度の問いで覚える）。
- 入る（13）: アプリが乱数を作って秘密の置き場（credentials.toml）に置き、<URL>/login?d=<乱数の sha256> を開く。
  頁で入ると 8 桁が出る。歯車か話すの招待コードの欄に打つと、8 桁と乱数を POST /api/claim に送り、返った token を
  招待コードの所に置く。乱数は替えが通ったら捨てる。
- 送る（24、26）: 写真は縮めない元を POST /api/photos へ。読みは呼ばない。答えの sha256 が端末の元と合った物だけを
  送った事にし、合わない・答えが無い物は photos/.hold-unsent.json に残して、次に写真を送る時に送り直す。
  端末の元は消さない（控えが回るまで）。
- 話す（24）: 預かりに /api/talk は無い。話すの画面は、Claude のアプリで話す案内と「Claude と繋ぐ」を出す。
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import logging
import os
import secrets
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import flet as ft

from seed import client
from seed.app import theme
from seed.app.strings import error_text
from seed.client import ClientError
from seed.records import Folder, Observation

if TYPE_CHECKING:
    from seed.app.main import App

log = logging.getLogger("seed.app.hold_link")

DEVICE_KEY = "hold_device"  # credentials.toml の、入り始めた端末の乱数の欄
UNSENT = ".hold-unsent.json"  # photos/ の下の、預かりに届いたと確かめられていない写真の一覧
# 送り直しても通らない断り（大きすぎる、形が違う）。一覧から外す（元は端末に残る）。
# 401・403（token）、404（口が無い）、408（遅い）、409（同じ物を受けている途中）、429（止められている）は、
# 写真を断ったのではないので残す。413（大きすぎる）などは外し、端末に残る事を画面に出す（検-092 の 3）
KEEP_STATUS = (401, 403, 404, 408, 409, 429)
HOLD_KEY = "hold_url"  # credentials.toml の、預かりと分かったサーバーの URL（開き直しても覚えている。検-110）
_LOCK = threading.Lock()  # 一覧を読んで書き直す間（送っている最中に足した観察を落とさない。検-092）


# ---------------------------------------------------------------- 見分け


def remembered(app: App, server: str | None = None) -> bool:
    """server（無ければ今のサーバー）を、端末のファイルに預かりと覚えているか（網に出ない）。"""
    want = (server or app.settings.server).rstrip("/")
    return bool(want) and str(app.settings.cred_extra.get(HOLD_KEY) or "").rstrip("/") == want


def remember(app: App, server: str | None = None) -> None:
    """server（無ければ今のサーバー）を預かりと端末のファイルに覚える。"""
    want = (server or app.settings.server).rstrip("/")
    if app.settings.cred_extra.get(HOLD_KEY) != want:
        app.settings.cred_extra[HOLD_KEY] = want
        app.settings.save_credentials()


def forget_other(app: App) -> None:
    """覚えている預かりの URL が今のサーバーと違えば消す（URL を替えた時）。"""
    if HOLD_KEY in app.settings.cred_extra and not remembered(app):
        app.settings.cred_extra.pop(HOLD_KEY, None)
        app.settings.save_credentials()


def on_hold(app: App) -> bool:
    """今のサーバーが預かりと分かっているか（聞いた覚えか、端末のファイルの覚え。網に出ない）。

    ファイルの覚えで「はい」の時は、メモリの覚え（client._HOLD）も埋める。動画（capture.py と Client.video）も
    同じ答えを見る様に（「預かりか」を見る所を一つに。検-110 の二度目）。
    """
    if client.known_hold(app.settings.server):
        return True
    if remembered(app):
        client.mark_hold(app.settings.server)
        return True
    return False


async def hold_server(app: App) -> bool:
    """写真と動画を預かりへ送るか（招待コードの欄に token が在り、サーバーが預かり）。

    もう預かりと覚えていれば網に出ない。まだなら、読む所がサーバーの人だけが URL ごとに一度聞く（届かなければ
    client.HOLD_MISS_S の間は聞き直さない）。読む所がサーバーでない人は、今まで通り網に出ない（検-098 の 1）。
    """
    if not app.settings.invite:
        return False
    if on_hold(app):
        if not remembered(app):  # メモリだけで知っていた（聞いた覚え）: 端末のファイルにも覚える
            remember(app)
        return True
    from seed.app.talk import read_via

    if read_via(app) != "server":
        return False
    if not await asyncio.to_thread(client.is_hold, app.settings.server):
        return False
    remember(app)
    return True


def forget_token(app: App, used: str) -> bool:
    """預かりが 401 で断った token を消す（入り直してもらう。検-098 の 3）。消したか。

    消すのは、今の token が断られた物（used）と同じ時だけ。その間に入り直した新しい token は消さない（検-110）。
    """
    if not used or app.settings.invite != used:
        return False
    app.settings.invite = ""
    app.settings.save()
    return True


# ---------------------------------------------------------------- 入る（§5.27 の 13）


def device_of(app: App) -> str:
    """置いてある乱数（無ければ空）。"""
    return str(app.settings.cred_extra.get(DEVICE_KEY) or "")


def start_login(app: App) -> str:
    """新しい乱数を作って秘密の置き場に置き、入る頁の URL を返す。乱数そのものは URL に入れない。"""
    device = client.new_device()
    app.settings.cred_extra[DEVICE_KEY] = device
    # 入る頁を開いた: 預かりと覚える（検-110）
    app.settings.cred_extra[HOLD_KEY] = app.settings.server.rstrip("/")
    app.settings.save_credentials()
    return client.hold_login_url(app.settings.server, device)


def drop_device(app: App) -> None:
    """乱数を捨てる（替えが通った時）。"""
    if app.settings.cred_extra.pop(DEVICE_KEY, None) is not None:
        app.settings.save_credentials()


def login_mark_of(app: App) -> str:
    """置いてある乱数の、入る頁と同じ短い印（無ければ空）。検-095。"""
    device = device_of(app)
    return client.login_mark(client.device_digest(device)) if device else ""


async def open_login(app: App) -> str:
    """入る頁を開く。ブラウザーを開けなければ、話すに出した URL を本人が開く。URL を返す（開かなければ空）。

    https でない預かり（この機械の中の http を除く）には、乱数を作らず開かない（検-093）。
    画面には頁と同じ短い印を出す（検-095）。
    """
    from seed.app.talk import say

    if not client.hold_url_ok(app.settings.server):
        say(app, app.t("hold_not_https"))
        app.refresh()
        return ""
    url = await asyncio.to_thread(start_login, app)
    say(app, app.t("hold_login", url=url) + "\n" + app.t("hold_login_mark", mark=login_mark_of(app)))
    app.refresh()
    try:
        await app.page.launch_url(url)
    except Exception as ex:  # noqa: BLE001  開けない端末（PC の窓の一部、テストの偽物）では URL を見せるだけ
        log.info("launch_url: %s", type(ex).__name__)
    return url


async def server_changed(app: App) -> None:
    """歯車でサーバーを替えた後。預かりなら入る頁を開く（前のサーバーの token が残っていても、入り直す）。"""
    if await asyncio.to_thread(client.is_hold, app.settings.server):
        remember(app)
        await open_login(app)


def claim(app: App, server: str, code: str) -> tuple[str, dict | Exception | None]:
    """8 桁と乱数を token に替える（網に出る。UI の外で呼ぶ）。settings_form.claim_pickup と同じ形で返す。

    乱数が無ければ（頁を開く前に打った）、("error", hold_no_device)。替えが通ったら乱数を捨てる。
    違う 8 桁の時は乱数を残す（同じ頁の 8 桁を打ち直せる）。
    """
    device = device_of(app)
    if not device:
        return "error", ClientError("hold_no_device", "open the sign-in page first")
    try:
        with client.Client(server, "", app.lang) as c:
            got = c.hold_claim(code, device)
    except ClientError as e:
        return "error", e
    drop_device(app)
    return "ok", got


# ---------------------------------------------------------------- 送る（§5.27 の 24、26）


def unsent_path(folder: Folder) -> Path:
    return folder.photos / UNSENT


def unsent(folder: Folder) -> list[dict]:
    """まだ届いたと確かめられていない物: [{"obs": 観察の名, "photos": [相対の道], "words": 本人の言葉をまだ送っていないか}]。

    ファイルが壊れていれば（JSON でない、並びでない）、名を変えて脇に退け（中身は残す）、空から始める（検-110）。
    """
    path = unsent_path(folder)
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        _set_aside(path)
        return []
    if not isinstance(got, list):
        _set_aside(path)
        return []
    out = []
    for e in got:
        if isinstance(e, dict) and isinstance(e.get("photos"), list) and isinstance(e.get("obs"), str):
            photos = [p for p in e["photos"] if isinstance(p, str)]
            if photos:
                out.append({"obs": e["obs"], "photos": photos, "words": bool(e.get("words"))})
    return out


def _set_aside(path: Path) -> None:
    """壊れた一覧を <名>.broken-<日時> に退ける（消さない）。退けられなければそのまま（次も空から読む）。"""
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    dest, n = path.with_name(f"{path.name}.broken-{stamp}"), 1
    while dest.exists():
        n += 1
        dest = path.with_name(f"{path.name}.broken-{stamp}-{n}")
    try:
        os.replace(path, dest)
    except OSError as ex:
        log.warning("could not set aside %s: %s", path.name, type(ex).__name__)
    else:
        log.warning("set aside a broken %s as %s", path.name, dest.name)


def write_unsent(folder: Folder, items: list[dict]) -> None:
    """一覧を書く（一時のファイルを盤に書き切ってから置き換え）。空なら消す。"""
    path = unsent_path(folder)
    if not items:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "x", encoding="utf-8") as f:
            f.write(json.dumps(items, ensure_ascii=False, indent=1))
            f.flush()
            os.fsync(f.fileno())  # 置き換える前に盤へ書き切る（電源が落ちても一覧が切れない）
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _change(folder: Folder, fn) -> None:
    """錠の中で一覧を読み直し、fn で変えて書く。"""
    with _LOCK:
        write_unsent(folder, fn(unsent(folder)))


def add_unsent(folder: Folder, obs_name: str, rels: list[str]) -> None:
    """送る前に一覧に足す（答えが来る前に落ちても、次に送り直せる）。もう一覧に在る写真は足さない。"""

    def fn(items: list[dict]) -> list[dict]:
        listed = {p for e in items for p in e["photos"]}
        new = [r for r in dict.fromkeys(rels) if r not in listed]
        return [*items, {"obs": obs_name, "photos": new, "words": True}] if new else items

    _change(folder, fn)


def drop_unsent(folder: Folder, obs_name: str, rels: set[str], words_sent: bool) -> None:
    """その観察の rels だけを一覧から外す（ほかの物は、その間に足された物も残る）。words_sent なら言葉も届いた印。"""

    def fn(items: list[dict]) -> list[dict]:
        out = []
        for e in items:
            if e["obs"] == obs_name:
                e = {**e, "photos": [p for p in e["photos"] if p not in rels]}
                if words_sent:
                    e["words"] = False
            if e["photos"]:
                out.append(e)
        return out

    _change(folder, fn)


def _in_folder(folder: Folder, rel: str) -> Path | None:
    """記録の中の写真の道。外を指す物と無い物は None。"""
    root = folder.root.resolve()
    p = (folder.root / rel).resolve()
    if not p.is_relative_to(root) or not p.is_file():
        return None
    return p


# 写真の口が一件だけを断った・止まっている時（409 受けている途中、503 休み、507 置き場が一杯）。その一件は残し、
# 後ろの物を送り続ける（検-092）
GO_ON_STATUS = (409, 503, 507)


def send_one(app: App, folder: Folder, entry: dict) -> dict:
    """一件を送る（網に出る）。{"sent", "left", "refused": [(道, 例外)], "error", "words"} を返す。

    送るのは記録の中の元（縮めない）。答えの files の sha256 に、送った中身の sha256 が在る物だけを送った物にする。
    束の合計が 413 なら、半分ずつに分けて送り直す。一枚でも 413 の物は、その一枚だけを refused にする（検-092）。
    ほかの誤りはそこで止め、まだの物は left、誤りは error に。words は本人の言葉が届いたか。
    """
    items = []
    for rel in entry["photos"]:
        p = _in_folder(folder, rel)
        if p is None:
            continue  # 端末から無くなった物は送れない（一覧から外す）
        b = p.read_bytes()
        items.append((rel, p.name, b, hashlib.sha256(b).hexdigest()))
    out: dict = {"sent": [], "left": [], "refused": [], "error": None, "words": False, "observation": None}
    if not items:
        return out
    record = None
    if entry.get("words"):
        path = folder.observations / f"{entry['obs']}.md"
        if path.is_file():
            record = Observation.read(path).record

    def go(batch: list) -> None:
        if out["error"] is not None:
            out["left"] += [it[0] for it in batch]
            return
        try:
            with app.client() as c:
                got = c.hold_photos(
                    [(it[1], it[2]) for it in batch],
                    None if out["words"] else record,
                    out["observation"],  # 分けた二つ目からの束は、先の束の観察に足す
                )
        except ClientError as ex:
            if ex.status == 413 and len(batch) > 1:
                mid = len(batch) // 2
                go(batch[:mid])
                go(batch[mid:])
            elif ex.status == 413:
                out["refused"].append((batch[0][0], ex))
            else:
                out["error"] = ex
                out["left"] += [it[0] for it in batch]
            return
        out["words"] = True  # 答えが来た: 言葉は届いた（後の束には付けない）
        if out["observation"] is None and isinstance(got.get("observation"), str):
            out["observation"] = got["observation"]
        have = {str(f.get("sha256")) for f in got["files"] if isinstance(f, dict)}
        for rel, _name, _b, digest in batch:
            (out["sent"] if digest in have else out["left"]).append(rel)

    go(items)
    return out


def deliver(app: App, folder: Folder) -> dict:
    """一覧の物を古い順に送る（網に出る）。{"sent", "left", "refused", "error", "token"} を返す。

    届かない時はそこで止め、残りは一覧に残す。送り直しても通らない断りは一覧から外す（元は端末に残る）。
    409・503・507 はその一件を残して後ろを続ける。一覧は丸ごと書き直さず、一件ごとに、送れた物と外す物だけを
    外す（検-092）。token は送るのに使った物（401 の時に、後から入った新しい token を消さないため。検-110）。
    """
    out: dict = {"sent": 0, "left": 0, "refused": [], "error": None, "token": app.settings.invite}
    for entry in unsent(folder):
        got = send_one(app, folder, entry)
        ex = got["error"]
        gone = set(entry["photos"]) - set(got["left"])  # 送れた物、413 の一枚、端末から無くなった物
        if (
            ex is not None
            and ex.status is not None
            and 400 <= ex.status < 500
            and ex.status not in KEEP_STATUS
        ):
            out["refused"].append((got["left"], ex))  # 送り直しても通らない
            gone = set(entry["photos"])
        drop_unsent(folder, entry["obs"], gone, got["words"])
        out["sent"] += len(got["sent"])
        if got["refused"]:
            out["refused"].append(([r for r, _ in got["refused"]], got["refused"][0][1]))
        if ex is not None and gone != set(entry["photos"]):
            out["error"] = ex
            if ex.status not in GO_ON_STATUS:
                break
    out["left"] = sum(len(e["photos"]) for e in unsent(folder))
    return out


async def send_observation(app: App, obs_name: str, rels: list[str]) -> None:
    """取り込んだ写真を預かりへ送り、前に届かなかった物も送り直す。結果を話すに一行ずつ出す。"""
    from seed.app.talk import say

    await asyncio.to_thread(add_unsent, app.folder, obs_name, rels)
    if not app.settings.invite:  # まだ入っていない、401 で token を消した後。入り直したら送る（検-110）
        say(app, app.t("hold_waiting"))
        return
    await resend(app)


async def resend(app: App) -> None:
    """送り直しの一覧の物を送る（入り直しが通った後にも一度呼ぶ）。結果を話すに一行ずつ出す。"""
    from seed.app.talk import say

    folder = app.folder
    if not app.settings.invite or not unsent(folder):
        return
    if app.state.get("hold_sending"):
        return  # 送っている最中。足した物は、その続きか次に送る
    app.state["hold_sending"] = True
    try:
        out = await asyncio.to_thread(deliver, app, folder)
    finally:
        app.state.pop("hold_sending", None)
    expired = out["error"] is not None and out["error"].status == 401  # token の期限切れか取り消し
    if expired and forget_token(app, out["token"]):
        say(app, app.t("hold_expired"))
    if out["sent"]:
        say(app, app.t("hold_sent", n=out["sent"]))
    for photos, ex in out["refused"]:
        say(
            app,
            app.t("hold_refused", n=len(photos), why=error_text(ex, app.lang, server=app.settings.server)),
        )
    if out["left"]:
        why = (
            error_text(out["error"], app.lang, server=app.settings.server)
            if out["error"]
            else app.t("hold_mismatch")
        )
        say(app, app.t("hold_not_sent", n=out["left"], why=why))


# ---------------------------------------------------------------- 話す（§5.27 の 15、17、24）


async def connect(app: App) -> None:
    """「Claude と繋ぐ」: 10 分の窓を開け、Claude のアプリで connector を足す案内を出す。"""
    from seed.app.talk import say

    used = app.settings.invite
    try:
        await app.call("connect_window")
    except ClientError as ex:
        if ex.status == 401:
            if forget_token(app, used):
                say(app, app.t("hold_expired"))
        else:
            say(app, error_text(ex, app.lang, server=app.settings.server))
    else:
        say(app, app.t("hold_connect_open", url=f"{app.settings.server}/mcp"))
    app.refresh()


def talk_card(app: App) -> ft.Control | None:
    """話すの画面の、預かりの案内（入っていなければ「預かりに入る」、入っていれば「Claude と繋ぐ」）。預かりでなければ None。"""
    if not on_hold(app):
        return None
    t = app.t
    if not app.settings.invite:
        mark = login_mark_of(app)  # 入る頁を開いた後は、頁と同じ印を見せ続ける（検-095）
        return ft.Column(
            [
                theme.muted(t("hold_login_ask")),
                *([theme.muted(t("hold_login_mark", mark=mark))] if mark else []),
                ft.TextButton(t("hold_login_button"), on_click=lambda e: app.page.run_task(open_login, app)),
            ],
            spacing=4,
            tight=True,
        )
    return ft.Column(
        [
            theme.muted(t("hold_talk")),
            ft.TextButton(t("hold_connect_button"), on_click=lambda e: app.page.run_task(connect, app)),
        ],
        spacing=4,
        tight=True,
    )
