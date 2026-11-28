# SPDX-License-Identifier: AGPL-3.0-or-later
"""パスキーの口と頁 /login（設計書 §5.22）。create_app が mount で足す。

流れ: 登録用のコード（台帳の範囲 enroll）でパスキーを作る → /login でパスキーだけで入る →
頁に出る受け取りコード（数字 8 桁、5 分、一度きり）をアプリの招待コードの欄に打つ → アプリが claim で token と替える。

パスキーのファイルと問いの値と webauthn の呼び出しは passkey.py（seed のほかの部品を import しない）。
門の答えの形（403 invite_required、429、受け付けを止めている 503）と記録は main.py の物を、本文の受け方は body.py の物を使う。
記録にもログにも、コード、token、鍵、問いの値、state は書かない。
"""

from __future__ import annotations

import datetime as dt
import json
import math
import threading

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from . import gate, pages
from . import passkey as PK
from .body import TooLarge, _counted, _declared, _error
from .limits import net_of
from .settings import Settings

RP_NAME = "seed"
BODY_MAX = 64 * 1024  # 端末の答えは数 KB
NOT_READY = "パスキーは準備中です"

# 断った時に頁に出す一文（来た人が見る）。reason の語は変えない
REJECTED = {
    "form": "答えの形が違います。頁を開き直して、もう一度ボタンを押してください。",
    "state": "時間が経ちました。もう一度ボタンを押してください。",
    "verify": "パスキーを確かめられませんでした。もう一度ボタンを押してください。",
    "user": "パスキーを確かめられませんでした。もう一度ボタンを押してください。",
    "unknown": "このパスキーは登録されていません。初めての時は、登録用のコードで作ってください。",
    "revoked": "このパスキーは使えなくなっています。渡した人に、新しい登録用のコードを頼んでください。",
    "used": "この登録用のコードは、もう使われています。",
    "exists": "このパスキーは、もう登録されています。「入る」のボタンで入れます。",
    "store": "今、書き込めません。少し待ってから、もう一度押してください。",
}
# 登録の口で、登録用のコードを断った時の一文。門の DENIED は招待コードの文なので使わない
ENROL_DENIED = {
    "missing": "登録用のコードが違います。渡された物を、もう一度確かめてください。",
    "unknown": "登録用のコードが違います。渡された物を、もう一度確かめてください。",
    "expired": "この登録用のコードは期限が切れています。渡した人に、新しい物を頼んでください。",
    "revoked": "この登録用のコードは、もう使われたか、取り消されています。渡した人に、新しい物を頼んでください。",
    "scope": "ここに入れるのは、登録用のコードです。招待コードではありません。",
}
CLAIM_REJECTED = {
    "unknown": "受け取りコードが違うか、5 分を過ぎました。もう一度 /login で入って、新しいコードを出してください。",
    "revoked": "このパスキーは使えなくなっています。渡した人に、新しい登録用のコードを頼んでください。",
    "store": "今、書き込めません。少し待ってから、もう一度打ってください。",
}


def mount(app: FastAPI, settings: Settings) -> None:
    """パスキーの五つの口と GET /login を足す。"""
    from . import main as M  # main が mount を呼ぶ時には、main の関数はもう在る

    book = PK.PasskeyBook(settings.passkey_file)
    pending = PK.Pending()
    pickups = PK.Pickups()
    lock = threading.Lock()  # 登録の確かめ直しと書き込み、受け取りの書き込みを一つずつに
    app.state.passkey_pending = pending
    app.state.passkey_pickups = pickups

    def unavailable():
        """家のサーバーは 404。用意が無ければ 503。使えれば None。"""
        if settings.home is not None:
            return _error(404, "not_found")
        if not settings.passkey_ready():
            return _error(503, "passkey_unavailable", detail=[NOT_READY])
        return None

    def owner(request: Request) -> str:
        """問いの値と受け取りコードの持ち主。番地を間違いの数えと同じに揃える（IPv6 は /64 で一つ。検-059）。"""
        return net_of(M._client_ip(request))

    def where() -> tuple[str, str]:
        rp = PK.site(settings.public_url)
        assert rp is not None  # passkey_ready で見てある
        return rp

    def closed(ip: str):
        """間違いを重ねた番地は 429。門と同じ答えで、一文だけパスキーの言い方にする。止めていなければ None。"""
        left = settings.tries.blocked(ip)
        if left <= 0:
            return None
        r = _error(
            429,
            "too_many_tries",
            detail=f"何度も間違えたので、あと {M._minutes(left)} 分ほど受け付けません。",
        )
        r.headers["Retry-After"] = str(math.ceil(left))
        return r

    def rejected(ip: str, action: str, actor: str, reason: str, error: str = "passkey_rejected"):
        settings.journal.deny(ip, actor or "?", action, f"断った: {reason}")
        words = CLAIM_REJECTED if error == "claim_rejected" else REJECTED
        return _error(403, error, reason=reason, detail=[words.get(reason, REJECTED["verify"])])

    async def body(request: Request) -> dict | None:
        try:
            raw = b"".join([c async for c in _counted(request.stream(), BODY_MAX, _declared(request))])
            data = json.loads(raw or b"{}")
        except (TooLarge, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def enrol(request: Request, action: str):
        """登録用のコード（x-seed-invite）を見る。（呼び名、ハッシュ、grants）か、断る答え。

        台帳の一件で、範囲に enroll がある物だけ。招待コードの一覧の物、ほかの範囲の token は 403 scope。
        知らない、期限切れ、取り消した物は間違えた一回に数える。
        """
        ip = M._client_ip(request)
        if (shut := closed(ip)) is not None:
            return shut
        code = (request.headers.get("x-seed-invite") or "").strip()
        who, why = settings.who(code)
        entry = None
        actor = "?"
        if who is None and why in ("expired", "revoked"):
            actor = settings._tokens.name_of(code) or "?"  # 台帳の行に合った物は、その行の呼び名で書く
        if who is not None:
            entry, _ = settings._tokens.find(code) if who.via == "token" else (None, "")
            if entry is None or gate.ENROLL not in entry.get("scope", ()):
                actor = who.name or f"（{who.via}）"  # 範囲の外は、分かった呼び名で書く
                who, why = None, "scope"
        if who is None or entry is None:
            settings.journal.deny(ip, actor, action, f"断った: {why}")
            M._missed(settings, ip, why, action)
            return _error(403, "invite_required", reason=why, detail=[ENROL_DENIED[why]])
        grants = [g for g in entry.get("grants") or ["member"] if g in gate.SCOPES] or ["member"]
        return str(entry["name"]), gate.code_hash(code), grants

    # ---- 登録

    @app.post("/api/passkey/register/options")
    async def register_options(request: Request):
        if (r := unavailable() or M._paused(settings)) is not None:
            return r
        got = enrol(request, "passkey.register")
        if not isinstance(got, tuple):
            return got
        name, sha, grants = got
        try:
            keys = await run_in_threadpool(PK.load, settings.passkey_file)
        except PK.PasskeyError:
            return rejected(M._client_ip(request), "passkey.register", name, "store")
        rp_id, _origin = where()
        user = PK.user_handle(keys, name)
        options, challenge = PK.registration_options(rp_id, RP_NAME, name, user, PK.live_ids(keys, name))
        state = pending.put(
            challenge,
            "register",
            {"name": name, "enrol": sha, "grants": grants, "user": user},
            owner(request),
        )
        return {"options": options, "state": state}

    def finish_register(name: str, sha: str, grants: list[str], user: str, got: dict) -> str:
        """確かめた後の書き込み。登録用のコードが今も生きているかを見直し、先に使った物にしてからパスキーを足す。

        先にコードを閉じるので、パスキーを書けなかった時はコードを出し直す事になるが、一つのコードで二つは作れない。
        """
        with lock:
            if PK.find(PK.load(settings.passkey_file), got["id"]) is not None:
                return "exists"
            if not gate.mark_enrolled(settings.tokens_path, sha):
                return "used"
            PK.add(
                settings.passkey_file,
                name,
                grants,
                got["id"],
                got["public_key"],
                got["sign_count"],
                user,
                got["transports"],
            )
        return ""

    @app.post("/api/passkey/register/verify")
    async def register_verify(request: Request):
        action = "passkey.register"
        if (r := unavailable() or M._paused(settings)) is not None:
            return r
        got = enrol(request, action)
        if not isinstance(got, tuple):
            return got
        name, sha, _grants = got
        ip = M._client_ip(request)
        data = await body(request)
        if data is None:
            return rejected(ip, action, name, "form")
        taken = pending.take(str(data.get("state") or ""), "register")
        if taken is None or taken[1].get("enrol") != sha or taken[1].get("name") != name:
            return rejected(ip, action, name, "state")
        challenge, extra = taken
        rp_id, origin = where()
        try:
            cred = PK.verify_registration(data.get("credential"), challenge, rp_id, origin)
        except PK.Rejected as e:
            return rejected(ip, action, name, e.reason)
        try:
            why = await run_in_threadpool(
                finish_register, name, sha, list(extra["grants"]), extra["user"], cred
            )
        except (PK.PasskeyError, gate.GateError, OSError):
            why = "store"
        if why:
            return rejected(ip, action, name, why)
        settings.journal.record(name, action, "通した")
        return {"name": name, "scopes": list(extra["grants"])}

    # ---- 入る

    @app.post("/api/passkey/login/options")
    async def login_options(request: Request):
        if (r := unavailable()) is not None:
            return r
        if (shut := closed(M._client_ip(request))) is not None:
            return shut
        rp_id, _origin = where()
        options, challenge = PK.login_options(rp_id)
        return {"options": options, "state": pending.put(challenge, "login", None, owner(request))}

    @app.post("/api/passkey/login/verify")
    async def login_verify(request: Request):
        action = "passkey.login"
        if (r := unavailable()) is not None:
            return r
        ip = M._client_ip(request)
        if (shut := closed(ip)) is not None:
            return shut

        def no(reason: str, actor: str = "?"):
            M._missed(settings, ip, "unknown", action)  # 入る答えの間違いも、門と同じに数える
            return rejected(ip, action, actor, reason)

        data = await body(request)
        if data is None:
            return no("form")
        taken = pending.take(str(data.get("state") or ""), "login")
        if taken is None:
            # 問いの値が無い・期限切れは数えない。ほかの人に押し出された本人が止まらないように（検-059）。
            # state は長い乱数なので、当てる試しにはならない
            return rejected(ip, action, "?", "state")
        challenge, _ = taken
        cred = data.get("credential")
        cid = PK.credential_id(cred)
        if cid is None:
            return no("form")
        entry, why = await run_in_threadpool(book.find, cid)
        if entry is None:
            return no(why)
        rp_id, origin = where()
        try:
            count = PK.verify_login(cred, challenge, rp_id, origin, entry)
        except PK.Rejected as e:
            return no(e.reason, entry["name"])
        try:
            await run_in_threadpool(PK.touch, settings.passkey_file, cid, count)
        except (PK.PasskeyError, OSError):
            return rejected(ip, action, entry["name"], "store")
        code = pickups.issue(entry["name"], list(entry["scope"]), cid, owner(request))
        settings.journal.record(entry["name"], action, "通した")
        return {
            "name": entry["name"],
            "scopes": list(entry["scope"]),
            "code": code,
            "seconds": int(pickups.life),
        }

    # ---- 受け取り（アプリが打つ）

    def mint(name: str, scopes: list[str]) -> tuple[str, str]:
        with lock:
            token = gate.add(settings.tokens_path, name, scopes, settings.passkey_days, via=gate.VIA_PASSKEY)
        expires = dt.date.today() + dt.timedelta(days=settings.passkey_days)
        return token, expires.isoformat()

    @app.post("/api/passkey/claim")
    async def claim(request: Request):
        action = "passkey.claim"
        if (r := unavailable() or M._paused(settings)) is not None:
            return r
        ip = M._client_ip(request)
        if (shut := closed(ip)) is not None:
            return shut
        data = await body(request)
        got = pickups.take(str((data or {}).get("code") or ""))
        if got is None:
            M._missed(settings, ip, "unknown", action)
            return rejected(ip, action, "?", "unknown", "claim_rejected")
        name, _scopes, cid = got
        entry, _why = await run_in_threadpool(book.find, cid)
        if entry is None or entry["name"] != name:
            return rejected(ip, action, name, "revoked", "claim_rejected")
        scopes = [s for s in entry["scope"] if s in gate.SCOPES]  # 今のパスキーの範囲で出す
        try:
            token, expires = await run_in_threadpool(mint, name, scopes)
        except (gate.GateError, OSError):
            return rejected(ip, action, name, "store", "claim_rejected")
        settings.journal.record(name, action, "通した")
        return {"token": token, "name": name, "scopes": scopes, "expires": expires}

    # ---- 頁

    @app.api_route("/login", methods=["GET", "HEAD"], response_class=HTMLResponse)
    async def login_page():
        """入る頁（開発中の確認用。本番は Caddy が site/login.html を配る）。家のサーバーでは 404。"""
        if settings.home is not None:
            return M._html(pages.not_found_html(), 404)
        return M._html(pages.login_html(settings.passkey_ready()))
