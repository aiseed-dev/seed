# SPDX-License-Identifier: AGPL-3.0-or-later
"""預かりのサービスの口（設計書 §5.27）。uvicorn の seed.hold.app:app。

- create_app(settings=None, ctx=None) が FastAPI を作る。ctx が無ければ settings（無ければ環境変数）から作る。
- B の hold/oauth.py と hold/mcp.py が在れば、その mount(app, ctx) を呼ぶ（/mcp と認可の口）。
- 一番外の層で、全部の答えに Cache-Control: no-store（5）。本文は口ごとの上限で受ける（BodyLimit と、
  大きい本文の口は口の中で数える）。
- アプリの token（kind app）で出来るのは、受け口と「Claude と繋ぐ」の窓を開ける事だけ（15）。
  持ち出し、消す、鍵を足す、繋ぎの取り消しは、本人の頁で、パスキーで入り直してから 5 分の間だけ。
- 本人の頁の印は cookie（__Host-、Secure、HttpOnly、SameSite=Strict、短い命）。物を変える操作は POST と頁の印。
- /api/read と /api/talk は置かない（404。24）。預かりの機械では Claude を呼ばない。
- 人のフォルダーは ctx.people.folder(id) だけで引く（20）。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import importlib
import json
import logging
import os
import re
import secrets
import threading
import time
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from starlette.background import BackgroundTask
from starlette.datastructures import MutableHeaders, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

from ..server import passkey as PK
from ..server.body import BodyLimit, SlowBody, TooLarge, _counted, _declared, _error
from ..server.limits import net_of
from . import enrol as E
from . import pages
from . import receive as RC
from .context import ACTIVE_MAX, WAIT_MAX, Busy, HoldContext
from .export import Exports
from .people import NoFolder, PeopleError
from .settings import HoldSettings, HoldSettingsError
from .tokens import APP, APP_TTL, TokenError

log = logging.getLogger("seed.hold")

RP_NAME = "seed"
COOKIE = "__Host-seed-hold"
SESSION_LIFE = 900.0  # 本人の頁の印の命（秒）
REAUTH_LIFE = 300.0  # 入り直してから、持ち出し・消す・鍵を足す・取り消すが出来る秒（15）
PICKUP_LIFE = 300.0  # 受け取りコードの命（§5.22 と同じ）
PICKUP_KEEP = 1000
OWNER_KEEP = 20  # 一つの番地が同時に持てる受け取りコード（passkey.OWNER_KEEP と同じ）
D_RE = re.compile(r"^[0-9a-f]{64}\Z")
SMALL_BODY = 4 * 1024
KEY_BODY = 64 * 1024  # 端末の答えは数 KB
PHOTOS_BODY = RC.PHOTOS_TOTAL_MAX + 1024 * 1024  # 写真の全体と、言葉の欄と form の枠
PAGE_HEADER = "x-seed-page"

REJECTED = {
    "form": "答えの形が違います。頁を開き直して、もう一度ボタンを押してください。",
    "state": "時間が経ちました。もう一度ボタンを押してください。",
    "bind": "時間が経ちました。頁を開き直して、もう一度ボタンを押してください。",
    "verify": "パスキーを確かめられませんでした。もう一度ボタンを押してください。",
    "user": "パスキーを確かめられませんでした。もう一度ボタンを押してください。",
    "unknown": "このパスキーは登録されていません。初めての時は、登録の頁で作ってください。",
    "revoked": "このパスキーは使えなくなっています。",
    "closed": "この置き場は使えなくなっています。",
    "suspended": "この置き場は、今止めています。預かる人に聞いてください。",
    "used": "この登録用のコードは、もう使われています。",
    "expired": "この登録用のコードは期限が切れています。渡した人に、新しい物を頼んでください。",
    "exists": "このパスキーは、もう登録されています。",
    "store": "今、書き込めません。少し待ってから、もう一度押してください。",
    "tries": "何度も間違えたので、しばらく受け付けません。10 分ほど待ってください。",
    "unavailable": pages.NOT_READY,
    "device": "この数字は、この頁を開いたアプリでだけ使えます。アプリから入り直してください。",
}
ENROL_UNKNOWN = "登録用のコードが違います。渡された物を、もう一度確かめてください。"
CLAIM_UNKNOWN = "数字が違うか、5 分を過ぎました。もう一度アプリから入り直してください。"
NEED_REAUTH = "先に、パスキーで入り直してください。"
BUSY_TEXT = "送っている途中の物があります。済んでから、もう一度送ってください。"
BUSY_ALL_TEXT = "今、受けが混んでいます。少し待ってから、もう一度送ってください。"
DELETE_WAIT = (
    5.0  # 本人の頁の消去で、走っている受けを待つ秒（Cloudflare の待ちより短く。済まなければ裏で続ける）
)
DELETE_PENDING = "消しています。受けている途中の物が済んだら、続きは自動で進みます。"
CLOSED_REASONS = ("closed", "deleted", "suspended", "unknown", "form", "unreadable")
NEED_SESSION = "本人の頁に入り直してください。"


def _status(reason: str) -> int:
    return {"unavailable": 503, "tries": 429}.get(reason, 403)


def _rejected(reason: str, error: str = "passkey_rejected", text: str = "") -> JSONResponse:
    return _error(
        _status(reason), error, reason=reason, detail=[text or REJECTED.get(reason, REJECTED["verify"])]
    )


def _html(text: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        text,
        status_code=status,
        headers={
            "Content-Security-Policy": pages.CSP,
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        },
    )


def _ip(request: Request) -> str:
    # uvicorn は Caddy の渡す X-Forwarded-For（CF-Connecting-IP）を客の番地にする（deploy/hold/seed-hold.service）
    return request.client.host if request.client else "unknown"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 一番外の層（§5.27 の 5）


class NoStore:
    """全部の答えに Cache-Control: no-store を付ける（在る値は上書き）。落ちた要求の 500 にも付ける。"""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def send_no_store(message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                message.setdefault("headers", [])
                MutableHeaders(scope=message)["cache-control"] = "no-store"
            await send(message)

        try:
            await self.app(scope, receive, send_no_store)
        except ClientDisconnect:
            return  # 相手が切った。誤りの跡は書かない（検-101 の 4）
        except Exception:
            log.exception("預かりの口で落ちた（%s %s）", scope.get("method"), scope.get("path"))
            if started:
                raise
            await _error(500, "internal")(scope, receive, send_no_store)


# B の口（認可と登録）。token もパスキーも無しで叩けるので、層で大きさと時間を掛ける（検-089、101）
B_SMALL = ("/register", "/token", "/revoke")
B_PAGES = ("/authorize", "/authorize/begin", "/authorize/finish", "/authorize/approve")


def limit_of(method: str, path: str) -> int | None:
    """層で受ける口の本文の上限。写真と動画の塊は口の中で数える（None）。/mcp は門の後なので B の部品のまま。"""
    if method != "POST":
        return None
    if path in B_SMALL:
        return SMALL_BODY
    if path in B_PAGES:
        return KEY_BODY
    if path in ("/api/claim", "/api/connect-window", "/api/video/start"):
        return SMALL_BODY
    if path.startswith("/api/video/") and path.endswith("/done"):
        return SMALL_BODY
    if path in ("/api/login/options", "/api/login/verify", "/api/enrol/options", "/api/enrol/verify"):
        return KEY_BODY
    if path.startswith("/me/"):
        return KEY_BODY
    return None


# ---------------------------------------------------------------- メモリの置き場


class Sessions:
    """本人の頁の印。cookie の値（乱数）のハッシュ → {person, until, mark, reauth}。メモリだけ。"""

    def __init__(self, clock=time.monotonic) -> None:
        self.clock = clock
        self._s: dict[str, dict] = {}
        self._lock = threading.Lock()

    def new(self, person: str, key: str = "") -> tuple[str, dict]:
        """新しい印。入ったばかりなので、入り直した時と同じに数える（5 分）。

        key は入った鍵の印（鍵の番号の sha256 の頭）。そのパスキーを外した時に drop_key で切る。
        """
        sid = secrets.token_urlsafe(32)
        now = self.clock()
        sess = {
            "key": _sha(sid),
            "person": person,
            "until": now + SESSION_LIFE,
            "mark": secrets.token_urlsafe(24),
            "reauth": now,
            "login_key": key,
        }
        with self._lock:
            for k in [k for k, s in self._s.items() if s["until"] <= now]:
                del self._s[k]
            self._s[sess["key"]] = sess
        return sid, sess

    def get(self, sid: str | None) -> dict | None:
        if not sid or len(sid) > 128:
            return None
        with self._lock:
            sess = self._s.get(_sha(sid))
            if sess is None:
                return None
            if sess["until"] <= self.clock():
                del self._s[sess["key"]]
                return None
            return sess

    def reauth(self, sess: dict) -> None:
        with self._lock:
            sess["reauth"] = self.clock()

    def recent(self, sess: dict) -> int:
        """入り直してからの残りの秒（0 なら入り直しが要る）。"""
        left = sess["reauth"] + REAUTH_LIFE - self.clock()
        return int(left) if left > 0 else 0

    def drop_person(self, person: str) -> None:
        with self._lock:
            for k in [k for k, s in self._s.items() if s["person"] == person]:
                del self._s[k]

    def drop_key(self, person: str, key: str) -> None:
        """その人の、その鍵で入った印を切る（パスキーを外した時。検-103）。"""
        with self._lock:
            for k in [k for k, s in self._s.items() if s["person"] == person and s.get("login_key") == key]:
                del self._s[k]


class Pickups:
    """受け取りコード（数字 8 桁、5 分、一度だけ）→（人の id、d、鍵の番号）。d に結ぶ（§5.27 の 13）。"""

    def __init__(self, clock=time.monotonic) -> None:
        self.clock = clock
        self._items: dict[str, tuple[float, str, str, str, str]] = {}  # 古い物が前
        self._lock = threading.Lock()

    def _sweep(self, now: float) -> None:
        for k in [k for k, v in self._items.items() if v[0] <= now]:
            del self._items[k]

    def issue(self, person: str, d: str, cid: str, owner: str) -> str:
        now = self.clock()
        with self._lock:
            self._sweep(now)
            mine = [k for k, v in self._items.items() if v[4] == owner]
            for k in mine[: max(0, len(mine) - OWNER_KEEP + 1)]:
                del self._items[k]
            while True:
                code = f"{secrets.randbelow(10**PK.CODE_DIGITS):0{PK.CODE_DIGITS}d}"
                if code not in self._items:
                    break
            self._items[code] = (now + PICKUP_LIFE, person, d, cid, owner)
            while len(self._items) > PICKUP_KEEP:
                del self._items[next(iter(self._items))]
        return code

    def take(self, code, d_of_device: str) -> tuple[str, str, str] | None | str:
        """コードと端末の乱数の sha256 が合う時だけ取り出して消す。（人の id、d、鍵の番号）。

        コードが無い・古い時は None、コードは在るが d が違う時は "device"（コードは消さない。覗いた人が
        違う乱数で打っても、本人のコードは残る。検-098 の 4、107 の 2）。
        """
        code = "".join(c for c in str(code or "") if c not in " -　")
        if len(code) != PK.CODE_DIGITS or not code.isdigit():
            return None
        with self._lock:
            got = self._items.get(code)
            if got is None or got[0] <= self.clock():
                self._items.pop(code, None)
                return None
            if not hmac.compare_digest(got[2], d_of_device):
                return "device"
            del self._items[code]
        return got[1], got[2], got[3]


class PhotoParser(MultiPartParser):
    """写真をメモリで受ける（全体の上限まで）。"""

    spool_max_size = PHOTOS_BODY


# ---------------------------------------------------------------- 作る


def _mount_b(app: FastAPI, ctx: HoldContext) -> None:
    """B の oauth.py と mcp.py が在れば mount(app, ctx) を呼ぶ。在るのに読めなければ、そのまま落とす。"""
    for name in ("oauth", "mcp"):
        full = f"seed.hold.{name}"
        try:
            mod = importlib.import_module(full)
        except ModuleNotFoundError as e:
            if e.name == full:
                continue
            raise
        mod.mount(app, ctx)


def forget_elsewhere(ctx: HoldContext, app: FastAPI | None):
    """消す順の (b) で、ほかの台帳からその人を外す関数（登録用のコード、客、途中の動画、印、窓。検-105、096）。"""

    def forget(person: str) -> None:
        E.forget_person(ctx.settings, person)
        ctx.made_observations.pop(person, None)
        st = app.state if app is not None else None
        oauth = getattr(st, "hold_oauth", None) if st is not None else None
        if oauth is not None and hasattr(oauth, "forget_person"):
            oauth.forget_person(person)
        videos = getattr(st, "videos", None) if st is not None else None
        (videos or RC.Videos(ctx)).forget(person)
        if st is not None and hasattr(st, "sessions"):
            st.sessions.drop_person(person)
        ctx.windows.close(person)

    return forget


def delete_account(ctx: HoldContext, app: FastAPI, person: str, wait_max: float = WAIT_MAX) -> bool:
    """消す順（§5.27 の 29）。済めば True。走っている受けが wait_max 秒で済まなければ False を返し、
    続きは裏で（受けが済むのを待ってから）消す（消しかけで止まらない。検-096 の 1）。記録には人の id と「消した」だけ。
    """
    forget = forget_elsewhere(ctx, app)

    def wait(pid: str) -> None:
        ctx.active.wait(pid, wait_max)

    try:
        ctx.people.delete_person(person, ctx.tokens, ctx.passkeys_path, wait=wait, forget=forget)
    except TimeoutError:

        def rest() -> None:
            try:
                ctx.active.wait(person, 24 * 3600.0)
            except TimeoutError:
                pass  # 一日待っても済まなければ、起きた時の続き（resume_deletions）に任せる
            try:
                ctx.people.delete_person(person, ctx.tokens, ctx.passkeys_path, forget=forget)
                ctx.audit(person, "delete", "消した")
            except Exception:
                log.exception("消す続きで落ちた")

        threading.Thread(target=rest, name="seed-hold-delete", daemon=True).start()
        ctx.audit(person, "delete", "続きを裏で消す")
        return False
    ctx.audit(person, "delete", "消した")
    return True


def create_app(settings: HoldSettings | None = None, ctx: HoldContext | None = None) -> FastAPI:
    if ctx is None:
        ctx = HoldContext(settings or HoldSettings.from_env())
    settings = ctx.settings
    if settings.public_url.lower().startswith("https://") and settings.decoder is None:
        # 本番の形で、解く役の口が指されていなければ起きない（同じ利用者の子で解かない。検-106）
        raise HoldSettingsError("SEED_HOLD_DECODER が無い（https の預かりは、解く役の口を指して起こす）")
    settings.make_dirs()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.ctx = ctx
    app.state.sessions = sessions = Sessions()
    app.state.pickups = pickups = Pickups()
    app.state.enrolments = enrolments = E.Enrolments(settings)
    app.state.videos = videos = RC.Videos(ctx)
    app.state.exports = exports = Exports()
    app.state.register = register = PK.Pending()  # 登録の問いの値（5 分、一度だけ）
    lock = threading.Lock()  # 登録の確かめ直しと書き込みを一つずつに

    # ---- 共の手

    async def body_json(request: Request) -> dict | None:
        try:
            data = json.loads(await request.body() or b"{}")
        except (ValueError, UnicodeDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def app_token(request: Request):
        """アプリの token（Authorization: Bearer）。通れば TokenInfo、だめなら None。connector の token は通らない。"""
        auth = request.headers.get("authorization") or ""
        scheme, _, raw = auth.partition(" ")
        if scheme.lower() != "bearer" or not raw.strip():
            return None
        try:
            return ctx.tokens.check(raw.strip(), APP)
        except (TokenError, PeopleError):
            return None

    def no_token():
        r = _error(401, "token", detail=["アプリから入り直してください。"])
        r.headers["WWW-Authenticate"] = "Bearer"
        return r

    def blocked(ip: str):
        if ctx.tries.blocked(ip) > 0:
            return _rejected("tries")
        return None

    def session(request: Request) -> dict | None:
        sess = sessions.get(request.cookies.get(COOKIE))
        if sess is None:
            return None
        try:
            if not ctx.people.is_open(sess["person"]):
                sessions.drop_person(sess["person"])
                return None
        except PeopleError:
            return None
        return sess

    async def mark_ok(request: Request, sess: dict) -> bool:
        """頁の印。頭の行（script の POST）か、form の page の欄（持ち出しの form）。"""
        got = request.headers.get(PAGE_HEADER)
        if got is None and request.headers.get("content-type", "").startswith(
            "application/x-www-form-urlencoded"
        ):
            try:
                form = parse_qs((await request.body()).decode("utf-8"), max_num_fields=4)
            except (UnicodeDecodeError, ValueError):
                form = {}
            got = (form.get("page") or [None])[0]
        return isinstance(got, str) and hmac.compare_digest(got.encode(), sess["mark"].encode())

    async def me_gate(request: Request, need_recent: bool = False):
        """本人の頁の POST の門。（印、None）か（None、断る答え）。"""
        sess = session(request)
        if sess is None:
            return None, _error(401, "session", detail=[NEED_SESSION])
        if not await mark_ok(request, sess):
            return None, _error(403, "page", detail=["頁を開き直してください。"])
        if need_recent and not sessions.recent(sess):
            return None, _error(403, "reauth", detail=[NEED_REAUTH])
        return sess, None

    def set_cookie(resp, sid: str) -> None:
        resp.set_cookie(
            COOKIE, sid, max_age=int(SESSION_LIFE), path="/", secure=True, httponly=True, samesite="strict"
        )

    def room_of(pid: str) -> tuple[int, str | None]:
        """（あと置けるバイト、越えた時の理由）。置ける量と盤の空きの小さい方。途中の動画も数える。"""
        quota = ctx.settings.quota_bytes - ctx.people.usage(pid) - videos.pending_bytes(pid)
        disk = ctx.people.disk_free() - ctx.settings.disk_floor_bytes
        return (max(0, quota), "quota") if quota <= disk else (max(0, disk), "disk")

    def app_rows(pid: str) -> list[dict]:
        """その人の生きているアプリの入口。{"id", "created", "last_used"}（HoldTokens.apps）。"""
        return ctx.tokens.apps(pid)

    def key_ref(cred_id: str) -> str:
        """頁に出すパスキーの印（鍵の番号そのものは出さない）。"""
        return _sha(cred_id)[:16]

    def passkey_rows(pid: str) -> list[dict]:
        out = []
        for k in PK.load(ctx.passkeys_path):
            if k.get("person") == pid and PK.live(k):
                out.append(
                    {
                        "ref": key_ref(k["id"]),
                        "name": k["name"],
                        "created": str(k.get("created", "")),
                        "last_used": str(k.get("last_used", "")),
                        "state": "live",
                    }
                )
        return out

    def revoke_passkey(pid: str, ref: str) -> str:
        """その人の生きているパスキーを一つ取り消す。"" か理由（unknown、last）。最後の一つは外さない。"""
        with lock:  # 数えてから外すまでを、この過程の中で一つずつに
            keys = PK.load(ctx.passkeys_path)
            mine = [k for k in keys if k.get("person") == pid and PK.live(k)]
            hit = [k for k in mine if hmac.compare_digest(key_ref(k["id"]), str(ref))]
            if not hit:
                return "unknown"
            if len(mine) <= 1:
                return "last"
            if not PK.remove(ctx.passkeys_path, hit[0]["id"], pid):
                return "unknown"
        # その鍵で入って作ったアプリの入口と、その鍵で入った本人の頁の印も切る（検-103）
        ref = key_ref(hit[0]["id"])
        ctx.tokens.revoke_key(pid, ref)
        sessions.drop_key(pid, ref)
        return ""

    # ---- 見分け

    @app.get("/health")
    async def health():
        return {"hold": True, "passkey": ctx.passkey_ready()}

    # ---- 登録（§5.27 の 10）

    @app.get("/enrol", response_class=HTMLResponse)
    async def enrol_page():
        return _html(pages.enrol_html(ctx.passkey_ready()))

    def enrol_person(row: dict) -> str | None:
        """そのコードの口座（人の id）。無ければ作って結ぶ。コードの口座にもうパスキーが在れば None。"""
        with lock:
            pid = row.get("person") or ""
            if pid:
                keys = PK.load(ctx.passkeys_path)
                if not ctx.people.is_open(pid) or PK.live_ids(keys, "", person=pid):
                    return None
                return pid
            pid = ctx.people.create(row["nick"])
            bound = enrolments.bind_person(row["sha256"], pid)
            if bound != pid:
                ctx.people.delete_person(pid, ctx.tokens, ctx.passkeys_path)
            return bound

    async def enrol_row(request: Request, data: dict | None, ip: str):
        """（使える一件）か、断る答え。違うコードは番地で数える。"""
        code = (data or {}).get("code")
        row, why = await run_in_threadpool(enrolments.find, code if isinstance(code, str) else "")
        if row is None:
            ctx.tries.fail(ip)
            ctx.audit(None, "enrol", f"断った: {why}")
            text = ENROL_UNKNOWN if why == E.UNKNOWN else REJECTED[why]
            return _error(403, "enrol_rejected", reason=why, detail=[text])
        return row

    @app.post("/api/enrol/options")
    async def enrol_options(request: Request):
        ip = _ip(request)
        if not ctx.passkey_ready():
            return _rejected("unavailable")
        if (r := blocked(ip)) is not None:
            return r
        row = await enrol_row(request, await body_json(request), ip)
        if not isinstance(row, dict):
            return row
        try:
            pid = await run_in_threadpool(enrol_person, row)
        except (OSError, PeopleError, E.EnrolError, PK.PasskeyError):
            return _rejected("store")
        if pid is None:
            return _rejected("used", "enrol_rejected")
        rp_id, _origin = ctx.site()
        options, challenge = PK.registration_options(rp_id, RP_NAME, row["nick"], PK.person_handle(pid), [])
        state = register.put(challenge, "register", {"person": pid, "enrol": row["sha256"]}, net_of(ip))
        return {"state": state, "options": options}

    def finish_enrol(row: dict, pid: str, cred: dict) -> str:
        with lock:
            if PK.find(PK.load(ctx.passkeys_path), cred["id"]) is not None:
                return "exists"
            if not ctx.people.is_open(pid):
                return "closed"
            if not enrolments.mark_used(row["sha256"], pid):
                return "used"
            PK.add(
                ctx.passkeys_path,
                row["nick"],
                ["read", "write"],
                cred["id"],
                cred["public_key"],
                cred["sign_count"],
                PK.person_handle(pid),
                cred["transports"],
                person=pid,
            )
        return ""

    @app.post("/api/enrol/verify")
    async def enrol_verify(request: Request):
        ip = _ip(request)
        if not ctx.passkey_ready():
            return _rejected("unavailable")
        if (r := blocked(ip)) is not None:
            return r
        data = await body_json(request)
        row = await enrol_row(request, data, ip)
        if not isinstance(row, dict):
            return row
        taken = register.take(str(data.get("state") or ""), "register")
        if (
            taken is None
            or taken[1].get("enrol") != row["sha256"]
            or taken[1].get("person") != row.get("person")
            or not row.get("person")
        ):
            return _rejected("state")
        challenge, extra = taken
        pid = extra["person"]
        rp_id, origin = ctx.site()
        try:
            cred = PK.verify_registration(data.get("credential"), challenge, rp_id, origin)
        except PK.Rejected as e:  # コードが正しい時の登録の失敗は数えない（§5.22 と同じ）
            ctx.audit(pid, "enrol", f"断った: {e.reason}")
            return _rejected(e.reason)
        try:
            why = await run_in_threadpool(finish_enrol, row, pid, cred)
        except (OSError, PK.PasskeyError, E.EnrolError, PeopleError):
            why = "store"
        if why:
            ctx.audit(pid, "enrol", f"断った: {why}")
            return _rejected(why)
        ctx.audit(pid, "enrol", "通した")
        return {"name": row["nick"]}

    # ---- 入る（§5.27 の 13）

    @app.get("/login", response_class=HTMLResponse)
    async def login_page(d: str | None = None):
        if d is None:
            return RedirectResponse("/me", status_code=303)
        if not D_RE.match(d):
            return _html(pages.simple("入る", "アプリから開き直してください。"), 400)
        return _html(pages.login_html(ctx.passkey_ready(), d))

    def login_bind(data: dict) -> dict[str, str] | None:
        d = data.get("d")
        if d in (None, ""):
            return {"purpose": "me"}
        if not isinstance(d, str) or not D_RE.match(d):
            return None
        return {"purpose": "app", "d": d}

    @app.post("/api/login/options")
    async def login_options(request: Request):
        data = await body_json(request)
        bind = login_bind(data or {})
        if bind is None:
            return _rejected("form")
        try:
            state, options = ctx.sign.begin("login", bind, ip=_ip(request))
        except PK.Rejected as e:
            return _rejected(e.reason)
        return {"state": state, "options": options}

    @app.post("/api/login/verify")
    async def login_verify(request: Request):
        ip = _ip(request)
        data = await body_json(request)
        bind = login_bind(data or {})
        if data is None or bind is None:
            return _rejected("form")
        cred = data.get("credential")
        try:
            pid = await run_in_threadpool(ctx.sign.finish, str(data.get("state") or ""), cred, bind, ip=ip)
        except PK.Rejected as e:
            return _rejected(e.reason)
        if "d" in bind:
            code = pickups.issue(pid, bind["d"], PK.credential_id(cred) or "", net_of(ip))
            return {"code": code, "seconds": int(PICKUP_LIFE)}
        sid, _sess = sessions.new(pid, key_ref(PK.credential_id(cred) or ""))
        resp = JSONResponse({"ok": True})
        set_cookie(resp, sid)
        return resp

    @app.post("/api/claim")
    async def claim(request: Request):
        ip = _ip(request)
        if (r := blocked(ip)) is not None:
            return r
        data = await body_json(request) or {}
        device = data.get("device")
        # device はアプリの乱数の 64 字の hex の文字。d はその ASCII の sha256 の hex（アプリと揃える）
        d_dev = _sha(device) if isinstance(device, str) and D_RE.match(device) else ""
        got = pickups.take(data.get("code"), d_dev)
        if got is None:
            ctx.tries.fail(ip)
            ctx.audit(None, "claim", "断った: unknown")
            return _rejected("unknown", "claim_rejected", CLAIM_UNKNOWN)
        if got == "device":  # コードは消さない（本人のコードは残る）
            ctx.tries.fail(ip)
            ctx.audit(None, "claim", "断った: device")
            return _rejected("device", "claim_rejected")
        pid, _d, cid = got
        entry, why = await run_in_threadpool(ctx.people.passkey, ctx.passkeys, cid)
        if entry is None or entry.get("person") != pid:
            ctx.audit(pid, "claim", f"断った: {why or 'revoked'}")
            return _rejected(why or "revoked", "claim_rejected")
        try:
            token = await run_in_threadpool(ctx.tokens.issue, pid, APP, ["write"], key=key_ref(cid))
        except (TokenError, OSError):
            return _rejected("store", "claim_rejected")
        ctx.audit(pid, "claim", "通した")
        expires = (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=APP_TTL)).date().isoformat()
        return {"token": token, "name": ctx.people.nick(pid) or "", "expires": expires}

    # ---- 受け口（§5.27 の 24、26、27）

    def receive_error(e: Exception) -> JSONResponse:
        if isinstance(e, NoFolder):
            if e.reason in CLOSED_REASONS:
                return _error(403, "closed", detail=[REJECTED["closed"]])
            # 開いている人の置き場の形の誤り（根が無い・外を指す）は、閉じた事と別に答える（検-098 の 11）
            return _error(500, "store", detail=[RC.STORE_TEXT])
        if isinstance(e, Busy):
            if e.everyone:  # 全部の人の上限（本文を読む前に断る）
                r = _error(503, "busy_all", detail=[BUSY_ALL_TEXT])
                r.headers["Retry-After"] = "10"
                return r
            return _error(429, "busy", detail=[BUSY_TEXT])
        assert isinstance(e, RC.ReceiveError)
        return _error(e.status, e.error, detail=[e.detail] if e.detail else [])

    @app.post("/api/photos")
    async def photos(request: Request):
        info = app_token(request)
        if info is None:
            return no_token()
        declared = _declared(request)
        if declared is not None and declared > PHOTOS_BODY:
            return _error(413, "too_large", detail=["一度に送る写真が多すぎます。分けて送ってください。"])
        if not request.headers.get("content-type", "").startswith("multipart/form-data"):
            return _error(400, "multipart_required")
        pid = info.person
        try:
            with ctx.active.enter(pid, ACTIVE_MAX):  # 人ごとの同じ時の受けの数（本文を読む前。検-100）
                # 写真の束は本文をメモリに持つので、全部の人で PHOTO_SLOTS 本まで。空くのを少し待ってから断る（検-108）
                if not await run_in_threadpool(ctx.photo_slots.take):
                    raise Busy(pid, everyone=True)
                try:
                    # 置ける量は本文を読む前に見る。Content-Length が無ければ、残りの量で読みながら数えて止める
                    room = await run_in_threadpool(room_of, pid)
                    if declared is not None:
                        RC._full(await run_in_threadpool(ctx.people.can_store, pid, declared))
                    limit = min(PHOTOS_BODY, room[0])
                    parser = PhotoParser(
                        request.headers,
                        _counted(request.stream(), limit, declared),
                        max_files=RC.PHOTOS_MAX + 1,
                        max_fields=5,
                        max_part_size=RC.RECORD_MAX,
                    )
                    try:
                        form = await parser.parse()
                    except TooLarge:
                        if limit < PHOTOS_BODY:
                            RC._full(room[1])
                        return _error(
                            413, "too_large", detail=["一度に送る写真が多すぎます。分けて送ってください。"]
                        )
                    except SlowBody:
                        return _error(
                            408, "timeout", detail=["送りが途中で止まりました。もう一度送ってください。"]
                        )
                    except MultiPartException as e:
                        return _error(400, "bad_form", detail=[e.message])
                    try:
                        uploads = [f for f in form.getlist("photos") if isinstance(f, UploadFile)]
                        raws = [await f.read() for f in uploads]
                        record = str(form.get("record") or "")
                        language = str(form.get("language") or "")
                        joined = form.get("observation")  # 先の束の観察の名（無くてもよい）
                        joined = joined if isinstance(joined, str) else None
                    finally:
                        await form.close()
                    out = await run_in_threadpool(RC.store_photos, ctx, pid, raws, record, language, joined)
                finally:
                    ctx.photo_slots.give()
        except (NoFolder, RC.ReceiveError, Busy) as e:
            return receive_error(e)
        ctx.audit(pid, "receive.photos", f"{len(raws)} 枚")
        return out

    @app.post("/api/video/start")
    async def video_start(request: Request):
        info = app_token(request)
        if info is None:
            return no_token()
        data = await body_json(request) or {}
        try:
            with ctx.active.enter(info.person, ACTIVE_MAX):
                upload = await run_in_threadpool(
                    videos.start, info.person, data.get("size"), data.get("sha256"), RC.where_of(data)
                )
        except (NoFolder, RC.ReceiveError, Busy) as e:
            return receive_error(e)
        return {"upload": upload}

    @app.put("/api/video/{upload}/{n}")
    async def video_chunk(request: Request, upload: str, n: int):
        info = app_token(request)
        if info is None:
            return no_token()
        declared = _declared(request)
        pid = info.person
        tmp = None
        try:
            with ctx.active.enter(pid, ACTIVE_MAX):  # 塊の本文を受けている間も数える（検-100）
                tmp, limit = await run_in_threadpool(videos.chunk_target, pid, upload, n, declared)
                try:
                    fd = os.open(
                        tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600
                    )
                    with os.fdopen(fd, "wb") as f:
                        async for chunk in _counted(request.stream(), limit, declared):
                            await run_in_threadpool(f.write, chunk)
                        f.flush()
                        await run_in_threadpool(os.fsync, f.fileno())
                    have = await run_in_threadpool(videos.chunk_done, pid, upload, n, tmp)
                finally:
                    videos.release(pid, upload, n)  # 取り置きを戻す（受け終えた時も、やめた時も）
        except (Busy, NoFolder, RC.ReceiveError) as e:
            return receive_error(e)
        except TooLarge:
            return _error(413, "too_large", detail=["塊が大きすぎます。100 MB より小さく分けてください。"])
        except SlowBody:
            return _error(408, "timeout", detail=["送りが途中で止まりました。もう一度送ってください。"])
        except FileNotFoundError:
            return _error(
                404, "upload", detail=["この動画の送りは見つかりません。初めから送り直してください。"]
            )
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        return {"received": have}

    @app.post("/api/video/{upload}/done")
    async def video_done(request: Request, upload: str):
        info = app_token(request)
        if info is None:
            return no_token()
        try:
            with ctx.active.enter(info.person, ACTIVE_MAX):
                out = await run_in_threadpool(videos.done, info.person, upload)
        except (NoFolder, RC.ReceiveError, Busy) as e:
            return receive_error(e)
        ctx.audit(info.person, "receive.video", "")
        return out

    @app.post("/api/connect-window")
    async def connect_window(request: Request):
        info = app_token(request)
        if info is None:
            return no_token()
        ctx.windows.open(info.person)
        ctx.audit(info.person, "connect.window", "アプリ")
        return {"seconds": int(ctx.windows.life)}

    # ---- 本人の頁（§5.27 の 15、17、28〜30）

    @app.get("/me", response_class=HTMLResponse)
    async def me(request: Request):
        sess = session(request)
        if sess is None:
            resp = _html(pages.me_login_html(ctx.passkey_ready()))
            if COOKIE in request.cookies:
                resp.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
            return resp
        pid = sess["person"]

        def gather():
            return (
                ctx.people.nick(pid) or "",
                ctx.tokens.connectors(pid),
                ctx.audit_lines(pid),
                passkey_rows(pid),
                app_rows(pid),
            )

        nick, conns, lines, keys, apps = await run_in_threadpool(gather)
        return _html(pages.me_html(nick, sess["mark"], sessions.recent(sess), conns, lines, keys, apps))

    @app.post("/me/apps/{row}/revoke")
    async def me_revoke_app(request: Request, row: str):
        """アプリの入口（token）を一本取り消す（端末を無くした時。検-094、103）。入り直しの後 5 分だけ。"""
        sess, err = await me_gate(request, need_recent=True)
        if err is not None:
            return err
        pid = sess["person"]
        if row not in {r["id"] for r in await run_in_threadpool(app_rows, pid)}:
            return _error(404, "not_found", detail=["その入口は見つかりません。"])
        n = await run_in_threadpool(ctx.tokens.revoke, row, pid)
        if not n:
            return _error(404, "not_found", detail=["その入口は見つかりません。"])
        ctx.windows.close(pid)
        ctx.audit(pid, "app.revoke", "")
        return {"revoked": n}

    @app.post("/me/passkeys/{ref}/revoke")
    async def me_revoke_passkey(request: Request, ref: str):
        """パスキーを一つ外す。最後の一つは外せない（検-094、103）。入り直しの後 5 分だけ。"""
        sess, err = await me_gate(request, need_recent=True)
        if err is not None:
            return err
        pid = sess["person"]
        try:
            why = await run_in_threadpool(revoke_passkey, pid, ref)
        except (OSError, PK.PasskeyError):
            why = "store"
        if why == "unknown":
            return _error(404, "not_found", detail=["そのパスキーは見つかりません。"])
        if why == "last":
            return _error(409, "last", detail=["最後のパスキーは外せません。先に二つ目を足してください。"])
        if why:
            return _rejected(why)
        ctx.audit(pid, "passkey.revoke", "")
        return {"revoked": 1}

    @app.post("/me/connect")
    async def me_connect(request: Request):
        sess, err = await me_gate(request)
        if err is not None:
            return err
        ctx.windows.open(sess["person"])
        ctx.audit(sess["person"], "connect.window", "本人の頁")
        return {"seconds": int(ctx.windows.life)}

    @app.post("/me/connections/{family}/revoke")
    async def me_revoke(request: Request, family: str):
        sess, err = await me_gate(request, need_recent=True)
        if err is not None:
            return err
        n = await run_in_threadpool(ctx.tokens.revoke_family, family, sess["person"])
        if not n:
            return _error(404, "not_found", detail=["その繋ぎは見つかりません。"])
        ctx.audit(sess["person"], "connect.revoke", "")
        return {"revoked": n}

    @app.post("/me/reauth")
    async def me_reauth(request: Request):
        sess, err = await me_gate(request)
        if err is not None:
            return err
        data = await body_json(request) or {}
        bind = {"purpose": "reauth", "session": sess["key"]}
        ip = _ip(request)
        if "state" not in data:
            try:
                state, options = ctx.sign.begin("reauth", bind, ip=ip)
            except PK.Rejected as e:
                return _rejected(e.reason)
            return {"state": state, "options": options}
        try:
            pid = await run_in_threadpool(
                ctx.sign.finish, str(data.get("state") or ""), data.get("credential"), bind, ip=ip
            )
        except PK.Rejected as e:
            return _rejected(e.reason)
        if pid != sess["person"]:
            return _rejected("user")
        sessions.reauth(sess)
        return {"seconds": int(REAUTH_LIFE)}

    @app.post("/me/export")
    async def me_export(request: Request):
        sess, err = await me_gate(request, need_recent=True)
        if err is not None:
            return err
        pid = sess["person"]
        try:
            folder = await run_in_threadpool(ctx.people.folder, pid)
        except NoFolder:
            return _error(403, "closed", detail=[REJECTED["closed"]])
        if not exports.claim(pid):
            return _error(409, "busy", detail=["持ち出しは、一つずつです。先の物が済むまで待ってください。"])
        ctx.audit(pid, "export", "")
        return StreamingResponse(
            exports.stream(pid, folder),
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="seed.zip"'},
            # 流す所が一度も動かずに切れても、印を外す（検-102）
            background=BackgroundTask(exports.release, pid),
        )

    @app.post("/me/delete")
    async def me_delete(request: Request):
        sess, err = await me_gate(request, need_recent=True)
        if err is not None:
            return err
        if exports.busy(sess["person"]):  # 持ち出しが先（検-096 の 5）
            return _error(409, "busy", detail=["持ち出しの途中です。済んでから、もう一度押してください。"])
        try:
            done = await run_in_threadpool(delete_account, ctx, app, sess["person"], DELETE_WAIT)
        except NoFolder:
            return _error(403, "closed", detail=[REJECTED["closed"]])
        if done:
            resp = JSONResponse({"deleted": True})
        else:
            resp = JSONResponse({"deleted": "pending", "detail": [DELETE_PENDING]}, status_code=202)
        resp.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
        return resp

    def finish_add(pid: str, nick: str, cred: dict) -> str:
        with lock:
            if PK.find(PK.load(ctx.passkeys_path), cred["id"]) is not None:
                return "exists"
            if not ctx.people.is_open(pid):
                return "closed"
            PK.add(
                ctx.passkeys_path,
                nick,
                ["read", "write"],
                cred["id"],
                cred["public_key"],
                cred["sign_count"],
                PK.person_handle(pid),
                cred["transports"],
                person=pid,
            )
        return ""

    @app.post("/me/passkeys")
    async def me_passkeys(request: Request):
        sess, err = await me_gate(request, need_recent=True)
        if err is not None:
            return err
        if not ctx.passkey_ready():
            return _rejected("unavailable")
        pid = sess["person"]
        nick = ctx.people.nick(pid) or ""
        data = await body_json(request) or {}
        rp_id, origin = ctx.site()
        if "state" not in data:
            keys = await run_in_threadpool(PK.load, ctx.passkeys_path)
            options, challenge = PK.registration_options(
                rp_id, RP_NAME, nick, PK.person_handle(pid), PK.live_ids(keys, "", person=pid)
            )
            state = register.put(
                challenge, "register", {"person": pid, "session": sess["key"]}, net_of(_ip(request))
            )
            return {"state": state, "options": options}
        taken = register.take(str(data.get("state") or ""), "register")
        if taken is None or taken[1].get("person") != pid or taken[1].get("session") != sess["key"]:
            return _rejected("state")
        try:
            cred = PK.verify_registration(data.get("credential"), taken[0], rp_id, origin)
        except PK.Rejected as e:
            ctx.audit(pid, "passkey.add", f"断った: {e.reason}")
            return _rejected(e.reason)
        try:
            why = await run_in_threadpool(finish_add, pid, nick, cred)
        except (OSError, PK.PasskeyError, PeopleError):
            why = "store"
        if why:
            return _rejected(why)
        ctx.audit(pid, "passkey.add", "通した")
        return {"ok": True}

    # ---- 層（後に足した物が外）

    app.add_middleware(BodyLimit, limit_of=limit_of)
    _mount_b(app, ctx)
    # 起きた時に、閉じた印の人を続きから消し、開いていない人と古い途中の動画を消す（検-096 の 3）。
    # B の客の台帳からも外せる様に、B を足した後で
    ctx.people.resume_deletions(ctx.tokens, ctx.passkeys_path, forget=forget_elsewhere(ctx, app))
    videos.sweep()
    app.add_middleware(NoStore)
    return app


def __getattr__(name: str):
    """uvicorn の seed.hold.app:app。初めて引かれた時に環境変数から作る（import しただけでは作らない）。"""
    if name == "app":
        made = create_app()
        globals()["app"] = made
        return made
    raise AttributeError(name)
