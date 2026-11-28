# SPDX-License-Identifier: AGPL-3.0-or-later
"""預かりの connector の入り方（OAuth。設計書 §5.27 の 14〜18）。

Claude の connector は MCP の認可の仕様の OAuth（PKCE は S256）で入る。部品は mcp の mcp.server.auth で、
戻り先の確かめ、本人に聞く頁、token の中身は seed の側（HoldOAuthProvider）が決める。

- 客の登録（/register）は、戻り先が字の通りに CALLBACK 一つで、秘密を持たない客（token_endpoint_auth_method
  が none）だけを受ける（16）。客の台帳は root/clients.json。許しが出ないまま PENDING_LIFE 秒過ぎた客は消す。
  許しの出ていない客の数に上限を置き、許しの出た客はその数に入れない（登録で上限を埋められても、繋いでいる人は
  止まらない。18）。
- /authorize は、戻り先が CALLBACK でない客をパスキーの問いを出さずに断り、許しの頁（/authorize/consent）へ送る。
  頁では、パスキーで入り直す（問いの値は、客の id・戻り先・範囲・PKCE の値・state に結ぶ）→ その人の
  「Claude と繋ぐ」の窓を見る → 範囲を出して本人が押す、の順で、押した後にだけコードを出す（17）。
- コードは一度だけ、命は CODE_LIFE 秒。token は人の id を subject に、預かりの /mcp の URL を resource にして出す。
  作り直しは HoldTokens.use_refresh（替える、二度目で家族を全部取り消す、30 秒の猶予）（18）。
- /mcp・/token・/register の間違いは番地で数えない（14）。許しの頁のパスキーの手だけ、客の番地を Sign に渡し、
  Sign が番地と鍵の番号の両方で数える。

ここから seed.server.main を import しない。記録（ctx.audit）に、コード、token、問いの値、state は書かない。
"""

from __future__ import annotations

import contextlib
import functools
import hmac
import html
import inspect
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import anyio
from mcp.server.auth.handlers.metadata import ProtectedResourceMetadataHandler
from mcp.server.auth.json_response import PydanticJSONResponse
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.routes import build_metadata, build_resource_metadata_url, create_auth_routes
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken, ProtectedResourceMetadata
from pydantic import AnyHttpUrl
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from ..server import passkey as PK
from . import locked, write_json
from . import tokens as T

CALLBACK = "https://claude.ai/api/mcp/auth_callback"  # Claude のアプリの戻り先（§5.27 の 16）
SCOPES = T.SCOPES  # read、write
CLIENTS_FILE = "clients.json"  # root の中の客の台帳
CODE_LIFE = 60  # コードの命（§5.27 の 18）
PENDING_LIFE = 300  # 許しが出ないまま、この秒を過ぎた客は消す（§5.27 の 18、検-107 の 1）
REQUEST_LIFE = (
    PENDING_LIFE  # /authorize から本人が押すまで（客が消えた後に押しても通らないので、客の命と同じ）
)
PENDING_MAX = 1000  # 許しの出ていない客の数の上限。許しの出た客は数えない（検-107 の 1）
REQUESTS_PER_CLIENT = 4  # 一つの客の、本人が押すのを待つ /authorize の数
CLIENT_NAME_MAX = 100  # 客の名の字の上限
CLIENT_JSON_MAX = 4096  # 一件の大きさ（登録の答えの JSON の字）の上限
STATE_MAX = 1024  # /authorize の state の字の上限
BODY_MAX = 64 * 1024  # 許しの頁の口の本文（パスキーの答えは数 KB）
CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{43}\Z")  # S256 の PKCE の値（32 バイトの base64url）
PURPOSE = "connect"  # Sign.begin の目的
NOT_OPEN = "アプリか本人の頁で「Claude と繋ぐ」を押してから、もう一度パスキーで確かめてください。"
GRANT_TYPES = {"authorization_code", "refresh_token"}
TOO_MANY = "何度も間違えたので、しばらく受け付けません。10 分ほど待ってから、もう一度押してください。"


# ---------------------------------------------------------------- 道


def issuer(settings) -> str:
    """認可の名（預かりの URL。終わりの / は付けない）。"""
    return settings.public_url.rstrip("/")


def resource_url(settings) -> str:
    """預かりの /mcp の URL。token の resource はこれだけ（§5.27 の 18）。"""
    return issuer(settings) + "/mcp"


def auth_settings(settings) -> AuthSettings:
    """部品の設定。issuer は預かりの URL（終わりの / を足さない。RFC 8414 の名は字の通りに比べる）、
    resource は預かりの /mcp で、token の resource をこれと比べる（validate_token_resource）。"""
    return AuthSettings(
        issuer_url=issuer(settings),
        resource_server_url=resource_url(settings),
        validate_token_resource=True,
        required_scopes=["read"],
    )


def _same_url(a: str | None, b: str) -> bool:
    """URL として同じか（大文字と既定の口の書き方は見ない。終わりの / は除く）。"""
    try:
        return str(AnyHttpUrl(a or "")).removesuffix("/") == str(AnyHttpUrl(b)).removesuffix("/")
    except ValueError:
        return False


# ---------------------------------------------------------------- token の形


class HoldAccessToken(AccessToken):
    family: str | None = None  # 取り消す時の家族（一つの繋ぎ）


class HoldRefreshToken(RefreshToken):
    family: str | None = None


def access_token(ctx, raw: str) -> HoldAccessToken | None:
    """connector の token を確かめる。通れば subject が人の id の AccessToken、だめなら None。

    アプリの token（kind app）と作り直し用は、種類が違うので HoldTokens.check が断る（§5.27 の 15）。
    resource は預かりの /mcp（台帳はこの一つの resource の token しか出さない）。
    """
    info = ctx.tokens.check(raw, T.CONNECTOR)
    if info is None:
        return None
    return HoldAccessToken(
        token=raw,
        client_id=info.client_id or "",
        scopes=sorted(info.scope),
        expires_at=info.expires_at,
        resource=resource_url(ctx.settings),
        subject=info.person,
        family=info.family,
    )


async def _call(fn, *args, **kwargs):
    """ctx の部品を呼ぶ。async ならそのまま、そうでなければ thread で（台帳の読み書きで止めない）。"""
    if inspect.iscoroutinefunction(fn):
        return await fn(*args, **kwargs)
    got = await anyio.to_thread.run_sync(functools.partial(fn, *args, **kwargs))
    if inspect.isawaitable(got):
        return await got
    return got


# ---------------------------------------------------------------- 客の台帳


class ClientsFull(Exception):
    """許しの出ていない客が上限まで在る。"""


class Clients:
    """客の台帳 root/clients.json（600。seed.hold の locked と write_json で書く）。

    {"clients": {"<客の id>": {"info": {...登録の欄...}, "created": 秒, "persons": {"<人の id>": 許した秒},
    "approved": 初めに許した秒か 0}}}。許しの出ていない客は PENDING_LIFE 秒で消える。
    許した人は全部覚える（一人の繋ぎが終わっても、ほかの人の作り直しを止めない）。
    中で ctx.tokens を呼ばない（同じフォルダーの鍵を取るので）。
    """

    def __init__(self, settings, clock=time.time) -> None:
        self.path = settings.root / CLIENTS_FILE
        self.clock = clock

    def _read(self) -> dict[str, dict]:
        try:
            data = json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            raise OSError("客の台帳を読めない") from None
        rows = data.get("clients") if isinstance(data, dict) else None
        return rows if isinstance(rows, dict) else {}

    def _live(self, row: dict, now: float) -> bool:
        return bool(row.get("approved")) or now - float(row.get("created") or 0) < PENDING_LIFE

    @staticmethod
    def _persons(row: dict) -> dict[str, float]:
        got = row.get("persons")
        return {str(k): float(v) for k, v in got.items()} if isinstance(got, dict) else {}

    def get(self, client_id: str) -> OAuthClientInformationFull | None:
        row = self._read().get(client_id) if isinstance(client_id, str) else None
        if row is None or not self._live(row, self.clock()):
            return None
        try:
            info = OAuthClientInformationFull.model_validate(row["info"])
        except (KeyError, ValueError):
            return None
        # 戻り先が CALLBACK 一つでない客は、知らない客にする（部品は、断る答えでも客の戻り先へ送るので）
        if [str(u) for u in info.redirect_uris or []] != [CALLBACK] or info.client_secret:
            return None
        return info

    def add(self, info: OAuthClientInformationFull) -> None:
        """許しの出ていない客を足す。古い物を落としてから数え、上限なら ClientsFull。"""
        now = self.clock()
        with locked(self.path):
            rows = {k: r for k, r in self._read().items() if self._live(r, now)}
            if sum(1 for r in rows.values() if not r.get("approved")) >= PENDING_MAX:
                raise ClientsFull
            rows[info.client_id] = {
                "info": info.model_dump(mode="json", exclude_none=True),
                "created": now,
                "persons": {},
                "approved": 0,
            }
            write_json(self.path, {"clients": rows})

    def approve(self, client_id: str, person: str) -> bool:
        """本人が許した客にする（PENDING_MAX に数えず、消えない）。許した人を足す。客が無ければ False。"""
        now = self.clock()
        with locked(self.path):
            rows = self._read()
            row = rows.get(client_id)
            if row is None or not self._live(row, now):
                return False
            persons = self._persons(row)
            persons[person] = now
            row["persons"] = persons
            row["approved"] = row.get("approved") or now
            row.pop("person", None)
            write_json(self.path, {"clients": rows})
        return True

    def approved(self) -> list[tuple[str, dict[str, float]]]:
        """許しの出た客の（客の id、{許した人の id: 許した秒}）。"""
        return [(k, self._persons(r)) for k, r in self._read().items() if r.get("approved")]

    def forget(self, client_ids: set[str] = frozenset(), person: str | None = None) -> int:
        """客を外す（client_ids）か、許した人から person を外す。許した人が居なくなった客も外す。外した数。"""
        now = self.clock()
        n = 0
        with locked(self.path):
            rows = self._read()
            keep = {}
            for k, r in rows.items():
                if k in client_ids or not self._live(r, now):
                    n += k in client_ids
                    continue
                if person is not None and r.get("approved"):
                    persons = self._persons(r)
                    if person in persons:
                        del persons[person]
                        r["persons"] = persons
                        n += 1
                        if not persons:
                            continue
                keep[k] = r
            if keep != rows or n:
                write_json(self.path, {"clients": keep})
        return n


# ---------------------------------------------------------------- 本人が押すのを待つ /authorize


@dataclass
class Ask:
    client_id: str
    redirect_uri: str
    scopes: list[str]
    code_challenge: str
    state: str
    created: float
    person: str = ""  # パスキーで分かった人
    grant: str = ""  # パスキーの後に頁へ渡す乱数。押す時にこれを見る
    sign_state: str = field(default="", repr=False)

    def bind(self) -> dict[str, str]:
        """パスキーの問いの値に結ぶ、その許しの中身（§5.27 の 17）。"""
        return {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "scope": " ".join(self.scopes),
            "code_challenge": self.code_challenge,
            "state": self.state,
        }


class Asks:
    """メモリの中だけ。命は REQUEST_LIFE 秒。一つの客に REQUESTS_PER_CLIENT まで（古い物から落とす）。"""

    def __init__(self, clock=time.time) -> None:
        self.clock = clock
        self._asks: dict[str, Ask] = {}
        self._lock = threading.Lock()

    def _sweep(self, now: float) -> None:
        for k in [k for k, a in self._asks.items() if now - a.created >= REQUEST_LIFE]:
            del self._asks[k]

    def put(self, ask: Ask) -> str:
        with self._lock:
            self._sweep(ask.created)
            mine = sorted((a.created, k) for k, a in self._asks.items() if a.client_id == ask.client_id)
            for _, k in mine[: max(0, len(mine) - REQUESTS_PER_CLIENT + 1)]:
                del self._asks[k]
            rid = secrets.token_urlsafe(24)
            self._asks[rid] = ask
            return rid

    def get(self, rid: str) -> Ask | None:
        with self._lock:
            self._sweep(self.clock())
            return self._asks.get(rid) if isinstance(rid, str) else None

    def pop(self, rid: str) -> Ask | None:
        with self._lock:
            return self._asks.pop(rid, None)

    def forget(self, person: str) -> int:
        """その人がパスキーを通した待ちを外す。外した数。"""
        with self._lock:
            mine = [k for k, a in self._asks.items() if a.person == person]
            for k in mine:
                del self._asks[k]
            return len(mine)


# ---------------------------------------------------------------- provider


class HoldOAuthProvider:
    """mcp.server.auth の OAuthAuthorizationServerProvider を seed の預かりで。"""

    def __init__(self, ctx, clock=time.time) -> None:
        self.ctx = ctx
        self.clock = clock
        self.clients = Clients(ctx.settings, clock)
        self.asks = Asks(clock)
        self._codes: dict[str, AuthorizationCode] = {}  # コードのハッシュ → コード（一度だけ）
        self._lock = threading.Lock()

    # ---- 客

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return await anyio.to_thread.run_sync(self.clients.get, client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        """戻り先が字の通りに CALLBACK 一つの、秘密を持たない客だけ（§5.27 の 16）。"""
        uris = [str(u) for u in client_info.redirect_uris or []]
        if uris != [CALLBACK]:
            raise RegistrationError("invalid_redirect_uri", f"戻り先は {CALLBACK} だけです")
        if client_info.token_endpoint_auth_method != "none" or client_info.client_secret:
            raise RegistrationError(
                "invalid_client_metadata",
                "受けるのは秘密を持たない客（token_endpoint_auth_method: none）だけです",
            )
        if not set(client_info.grant_types) <= GRANT_TYPES or client_info.response_types != ["code"]:
            raise RegistrationError("invalid_client_metadata", "authorization_code と code だけです")
        if len(client_info.client_name or "") > CLIENT_NAME_MAX:
            raise RegistrationError("invalid_client_metadata", "客の名が長すぎます")
        if len(client_info.model_dump_json(exclude_none=True)) > CLIENT_JSON_MAX:
            raise RegistrationError("invalid_client_metadata", "登録の中身が大きすぎます")
        await anyio.to_thread.run_sync(self._sweep_approved)
        try:
            await anyio.to_thread.run_sync(self.clients.add, client_info)
        except ClientsFull:
            raise RegistrationError(
                "invalid_client_metadata", "今は新しい客を受けられません。少し待ってください"
            ) from None

    def _sweep_approved(self) -> None:
        """許しの出た客のうち、許した人の誰にも、許してから PENDING_LIFE 秒を過ぎて生きている繋ぎが無い物を外す。"""
        now = self.clock()
        gone = set()
        for cid, persons in self.clients.approved():
            live = False
            for person, at in persons.items():
                if now - at < PENDING_LIFE:
                    live = True
                    break
                try:
                    if any(c.get("client_id") == cid for c in self.ctx.tokens.connectors(person)):
                        live = True
                        break
                except Exception:  # noqa: BLE001  台帳が読めない時は外さない（繋いでいる人を止めない側）
                    live = True
                    break
            if not live:
                gone.add(cid)
        if gone:
            self.clients.forget(gone)

    def forget_person(self, person: str) -> int:
        """人を消す時（§5.27 の 29）。客の台帳の許した人と、メモリの待ちとコードから、その人を外す。外した数。

        許した人が居なくなった客は台帳から外す。token は tokens.forget_person が外す（ここでは触らない）。
        """
        n = self.clients.forget(person=person)
        n += self.asks.forget(person)
        with self._lock:
            for k in [k for k, c in self._codes.items() if c.subject == person]:
                del self._codes[k]
                n += 1
        return n

    # ---- /authorize

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        """戻り先、resource、範囲、PKCE の値を見てから、許しの頁の URL を返す。パスキーの問いはまだ出さない。"""
        redirect = str(params.redirect_uri)
        if redirect != CALLBACK or [str(u) for u in client.redirect_uris or []] != [CALLBACK]:
            raise AuthorizeError("invalid_request", "戻り先が違います")
        if params.resource is not None and not _same_url(params.resource, resource_url(self.ctx.settings)):
            raise AuthorizeError("invalid_target", "resource は預かりの /mcp だけです")
        scopes = [s for s in SCOPES if s in set(params.scopes or SCOPES)]
        if set(params.scopes or SCOPES) - set(SCOPES) or "read" not in scopes:
            raise AuthorizeError("invalid_scope", "範囲は read か read write です")
        if not CHALLENGE_RE.match(params.code_challenge or ""):
            raise AuthorizeError("invalid_request", "code_challenge の形が違います")
        if len(params.state or "") > STATE_MAX:
            raise AuthorizeError("invalid_request", "state が長すぎます")
        ask = Ask(client.client_id, redirect, scopes, params.code_challenge, params.state or "", self.clock())
        rid = self.asks.put(ask)
        return f"{issuer(self.ctx.settings)}/authorize/consent?r={rid}"

    def issue_code(self, ask: Ask, scopes: list[str]) -> str:
        """本人が押した後のコード（一度だけ、CODE_LIFE 秒）。戻り先の URL（code と state 付き）を返す。"""
        code = secrets.token_urlsafe(32)
        now = self.clock()
        entry = AuthorizationCode(
            code=code,
            scopes=scopes,
            expires_at=now + CODE_LIFE,
            client_id=ask.client_id,
            code_challenge=ask.code_challenge,
            redirect_uri=AnyHttpUrl(ask.redirect_uri),
            redirect_uri_provided_explicitly=True,
            resource=resource_url(self.ctx.settings),
            subject=ask.person,
        )
        with self._lock:
            for k in [k for k, c in self._codes.items() if c.expires_at <= now]:
                del self._codes[k]
            self._codes[T.token_hash(code)] = entry
        return construct_redirect_uri(ask.redirect_uri, code=code, state=ask.state or None)

    # ---- /token

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str):
        """コードは一度だけ。読んだ時に消す（PKCE が違った答えでも、そのコードはもう使えない）。"""
        with self._lock:
            entry = self._codes.pop(T.token_hash(authorization_code or ""), None)
        if entry is None or entry.client_id != client.client_id or entry.expires_at < self.clock():
            return None
        return entry

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        if not _same_url(authorization_code.resource, resource_url(self.ctx.settings)):
            raise TokenError("invalid_target", "resource は預かりの /mcp だけです")
        person = authorization_code.subject or ""
        try:
            access, refresh = await anyio.to_thread.run_sync(
                self.ctx.tokens.issue_connection, person, authorization_code.scopes, client.client_id
            )
        except T.TokenError:
            raise TokenError("invalid_grant", "繋げません") from None
        await _call(self.ctx.audit, person, "oauth.connect", " ".join(authorization_code.scopes))
        return OAuthToken(
            access_token=access,
            expires_in=T.CONNECTOR_TTL,
            scope=" ".join(authorization_code.scopes),
            refresh_token=refresh,
        )

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str):
        """作り直し用を確かめる。使った物の二度目（猶予の外）は、HoldTokens.check が家族を全部取り消して None。"""
        info = await anyio.to_thread.run_sync(self.ctx.tokens.check, refresh_token, T.REFRESH)
        if info is None or info.client_id != client.client_id:
            return None
        return HoldRefreshToken(
            token=refresh_token,
            client_id=client.client_id,
            scopes=sorted(info.scope),
            expires_at=info.expires_at,
            resource=resource_url(self.ctx.settings),
            subject=info.person,
            family=info.family,
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: HoldRefreshToken, scopes: list[str]
    ) -> OAuthToken:
        """替える（範囲は出した時のまま。狭める頼みは受けても狭めない）。"""
        pair = await anyio.to_thread.run_sync(
            functools.partial(self.ctx.tokens.use_refresh, refresh_token.token, client_id=client.client_id)
        )
        if pair is None:
            raise TokenError("invalid_grant", "作り直し用が使えません")
        access, refresh = pair
        return OAuthToken(
            access_token=access,
            expires_in=T.CONNECTOR_TTL,
            scope=" ".join(refresh_token.scopes),
            refresh_token=refresh,
        )

    # ---- /mcp と /revoke

    async def load_access_token(self, token: str) -> HoldAccessToken | None:
        return await anyio.to_thread.run_sync(access_token, self.ctx, token)

    async def revoke_token(self, token) -> None:
        """その繋ぎ（家族）の token を全部取り消す。"""
        family = getattr(token, "family", None)
        if not family or not token.subject:
            return
        await anyio.to_thread.run_sync(
            functools.partial(self.ctx.tokens.revoke_family, family, person=token.subject)
        )
        await _call(self.ctx.audit, token.subject, "oauth.revoke", "")


# ---------------------------------------------------------------- 許しの頁

PAGE_CSS = """
body{font-family:system-ui,sans-serif;max-width:32rem;margin:2rem auto;padding:0 1rem;line-height:1.7}
button{font-size:1rem;padding:.6rem 1rem;margin:.3rem .3rem .3rem 0;border-radius:.5rem}
.say{min-height:1.5rem;font-weight:bold}
"""

PAGE_JS = """
(function(){
"use strict";
function $(id){return document.getElementById(id);}
function enc(buf){var a=new Uint8Array(buf),s="";for(var i=0;i<a.length;i++){s+=String.fromCharCode(a[i]);}
return btoa(s).replace(/\\+/g,"-").replace(/\\//g,"_").replace(/=+$/,"");}
function dec(t){t=String(t).replace(/-/g,"+").replace(/_/g,"/");while(t.length%4){t+="=";}
var s=atob(t),a=new Uint8Array(s.length);for(var i=0;i<s.length;i++){a[i]=s.charCodeAt(i);}return a.buffer;}
function say(text){$("say").textContent=text||"";}
async function post(path,body){
var r=await fetch(path,{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify(body||{}),
cache:"no-store",credentials:"same-origin"});var j={};try{j=await r.json();}catch(e){}return {ok:r.ok,body:j};}
function words(r){return (r.body&&r.body.detail)||"うまくいきませんでした。Claude から、もう一度繋いでください。";}
var rid=document.body.getAttribute("data-r"),grant="";
if(!window.PublicKeyCredential||!navigator.credentials){say("このブラウザーではパスキーを使えません。");$("go").disabled=true;return;}
$("go").addEventListener("click",async function(){
say("");this.disabled=true;
try{
var o=await post("/authorize/begin",{r:rid});if(!o.ok){say(words(o));return;}
var pk=o.body.options;pk.challenge=dec(pk.challenge);(pk.allowCredentials||[]).forEach(function(c){c.id=dec(c.id);});
var c=await navigator.credentials.get({publicKey:pk});var r=c.response;
var ans={id:c.id,rawId:enc(c.rawId),type:c.type,response:{clientDataJSON:enc(r.clientDataJSON),
authenticatorData:enc(r.authenticatorData),signature:enc(r.signature),userHandle:r.userHandle?enc(r.userHandle):null},
clientExtensionResults:c.getClientExtensionResults?c.getClientExtensionResults():{}};
var v=await post("/authorize/finish",{r:rid,state:o.body.state,credential:ans});
if(!v.ok){say(words(v));return;}
grant=String(v.body.grant||"");$("who").hidden=true;$("pick").hidden=false;
if((v.body.scopes||[]).indexOf("write")<0){$("rw").hidden=true;}
}catch(e){say("パスキーを使えませんでした。もう一度押してください。");}
finally{this.disabled=false;}
});
async function pick(scope){
say("");$("ro").disabled=true;$("rw").disabled=true;
try{var a=await post("/authorize/approve",{r:rid,grant:grant,scope:scope});
if(!a.ok){say(words(a));return;}location.href=String(a.body.redirect);}
finally{$("ro").disabled=false;$("rw").disabled=false;}
}
$("ro").addEventListener("click",function(){pick("read");});
$("rw").addEventListener("click",function(){pick("read write");});
})();
"""


def consent_html(rid: str, nonce: str) -> str:
    """許しの頁。素の HTML と頁の中の script（nonce 付き）。"""
    e = html.escape
    return f"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Claude と繋ぐ — seed</title><meta name="color-scheme" content="light dark">
<style nonce="{e(nonce)}">{PAGE_CSS}</style></head>
<body data-r="{e(rid)}">
<h1>Claude と繋ぐ</h1>
<p>Claude に、あなたの記録を渡します。戻り先は claude.ai です。</p>
<div id="who">
<p>まず、パスキーで本人かどうかを確かめます。</p>
<p><button id="go" type="button">パスキーで確かめる</button></p>
</div>
<div id="pick" hidden>
<p>Claude に渡す範囲を選んでください。</p>
<p><button id="ro" type="button">読むだけ</button><button id="rw" type="button">読む・書く</button></p>
<p>「読む・書く」では、Claude が読みの行と、あなたの言葉の行を書けます。</p>
</div>
<p class="say" id="say" role="status" aria-live="polite"></p>
<script nonce="{e(nonce)}">{PAGE_JS}</script>
</body></html>
"""


def _page_headers(nonce: str) -> dict[str, str]:
    return {
        "Content-Security-Policy": (
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        ),
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
    }


def _ip(request: Request) -> str:
    """客の番地（A2 の app._ip と同じ取り方。uvicorn が Caddy の渡す X-Forwarded-For を客の番地にする）。

    Sign はこの番地と鍵の番号の両方で間違いを数える（§5.27 の 14）。/mcp・/token・/register は数えない。
    """
    return request.client.host if request.client else "unknown"


def _no(status: int, error: str, detail: str) -> JSONResponse:
    return JSONResponse(
        {"error": error, "detail": detail}, status_code=status, headers={"Cache-Control": "no-store"}
    )


class _NoStore:
    """答えに Cache-Control: no-store を付ける ASGI の包み（§5.27 の 5。部品の答えの public, max-age も替える）。"""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        async def send_no_store(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["cache-control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_no_store)


# ---------------------------------------------------------------- 口を足す


def mount(app, ctx, clock=time.time) -> HoldOAuthProvider:
    """認可の口を app に足す。足した provider を返す（app.state.hold_oauth にも置く）。

    口: GET/POST /authorize、POST /token、POST /register、POST /revoke、
    GET /.well-known/oauth-authorization-server、GET /.well-known/oauth-protected-resource（と /mcp 付きの道）、
    GET /authorize/consent、POST /authorize/begin・/authorize/finish・/authorize/approve。
    使う ctx: settings（public_url、root）、tokens、people（Sign の中）、sign.begin/finish、windows.is_open/close、audit。
    """
    settings = ctx.settings
    provider = HoldOAuthProvider(ctx, clock)
    auth = auth_settings(settings)
    iss = auth.issuer_url
    regs = ClientRegistrationOptions(enabled=True, valid_scopes=list(SCOPES), default_scopes=list(SCOPES))
    revs = RevocationOptions(enabled=True)

    # 部品の metadata は秘密を持つ客の書き方なので、秘密を持たない客だけの物に替える
    meta = build_metadata(iss, None, regs, revs)
    meta.token_endpoint_auth_methods_supported = ["none"]
    meta.revocation_endpoint_auth_methods_supported = ["none"]

    async def as_metadata(request: Request) -> Response:
        return PydanticJSONResponse(content=meta)

    prm = ProtectedResourceMetadata(
        resource=auth.resource_server_url,
        authorization_servers=[iss],
        scopes_supported=list(SCOPES),
    )
    prm_handler = ProtectedResourceMetadataHandler(prm)
    prm_path = urlsplit(str(build_resource_metadata_url(auth.resource_server_url))).path

    routes = [
        r
        for r in create_auth_routes(provider, iss, client_registration_options=regs, revocation_options=revs)
        if r.path != "/.well-known/oauth-authorization-server"
    ]
    routes += [
        Route("/.well-known/oauth-authorization-server", endpoint=as_metadata, methods=["GET"]),
        Route(prm_path, endpoint=prm_handler.handle, methods=["GET"]),
        Route("/.well-known/oauth-protected-resource", endpoint=prm_handler.handle, methods=["GET"]),
    ]

    # ---- 許しの頁

    origin = issuer(settings)

    async def body_of(request: Request) -> dict | None:
        """許しの頁の口の本文。JSON で、元が預かりの名（在れば）の物だけ。"""
        if not (request.headers.get("content-type") or "").lower().startswith("application/json"):
            return None
        o = request.headers.get("origin")
        if o is not None and o.rstrip("/") != origin:
            return None
        raw = b""
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > BODY_MAX:
                return None
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def ask_of(data: dict | None) -> tuple[str, Ask | None]:
        rid = str((data or {}).get("r") or "")
        return rid, provider.asks.get(rid) if rid else None

    async def consent(request: Request) -> Response:
        rid = request.query_params.get("r") or ""
        if provider.asks.get(rid) is None:
            return HTMLResponse(
                "<!doctype html><meta charset='utf-8'><p>時間が経ちました。Claude から、もう一度繋いでください。</p>",
                status_code=404,
                headers={"Cache-Control": "no-store"},
            )
        nonce = secrets.token_urlsafe(16)
        return HTMLResponse(consent_html(rid, nonce), headers=_page_headers(nonce))

    async def begin(request: Request) -> Response:
        data = await body_of(request)
        _, ask = ask_of(data)
        if ask is None:
            return _no(404, "expired", "時間が経ちました。Claude から、もう一度繋いでください。")
        if ask.person:
            return _no(409, "done", "もう確かめました。範囲を選んでください。")
        try:
            state, options = await _call(ctx.sign.begin, PURPOSE, ask.bind(), ip=_ip(request))
        except PK.Rejected as e:
            if e.reason == "tries":
                return _no(429, "too_many_tries", TOO_MANY)
            return _no(
                503,
                "passkey_unavailable",
                "今はパスキーを使えません。少し待ってから、もう一度押してください。",
            )
        except Exception:  # noqa: BLE001
            return _no(
                503,
                "passkey_unavailable",
                "今はパスキーを使えません。少し待ってから、もう一度押してください。",
            )
        ask.sign_state = state
        return JSONResponse({"state": state, "options": options}, headers={"Cache-Control": "no-store"})

    async def finish(request: Request) -> Response:
        data = await body_of(request)
        _, ask = ask_of(data)
        if ask is None:
            return _no(404, "expired", "時間が経ちました。Claude から、もう一度繋いでください。")
        if ask.person:
            return _no(409, "done", "もう確かめました。範囲を選んでください。")
        state = str(data.get("state") or "")
        try:
            # 問いの値は、この許しの中身（客、戻り先、範囲、PKCE の値、state）に結んである。違えば Sign が断る
            person = await _call(ctx.sign.finish, state, data.get("credential"), ask.bind(), ip=_ip(request))
        except PK.Rejected as e:
            if e.reason == "tries":
                return _no(429, "too_many_tries", TOO_MANY)
            return _no(403, "passkey_rejected", "パスキーを確かめられませんでした。もう一度押してください。")
        except Exception:  # noqa: BLE001  読めない答えも、同じに断る（コードを出さない側）
            return _no(403, "passkey_rejected", "パスキーを確かめられませんでした。もう一度押してください。")
        if not isinstance(person, str) or not person:
            return _no(403, "passkey_rejected", "パスキーを確かめられませんでした。もう一度押してください。")
        if not await _call(ctx.windows.is_open, person):
            await _call(ctx.audit, person, "oauth.authorize", "断った: 窓が閉じている")
            return _no(403, "window_closed", NOT_OPEN)
        ask.person, ask.grant = person, secrets.token_urlsafe(24)
        return JSONResponse({"grant": ask.grant, "scopes": ask.scopes}, headers={"Cache-Control": "no-store"})

    async def approve(request: Request) -> Response:
        data = await body_of(request)
        rid, ask = ask_of(data)
        if ask is None:
            return _no(404, "expired", "時間が経ちました。Claude から、もう一度繋いでください。")
        grant = str(data.get("grant") or "")
        if not ask.person or not ask.grant or not hmac.compare_digest(grant.encode(), ask.grant.encode()):
            return _no(403, "not_confirmed", "先にパスキーで確かめてください。")
        picked = str(data.get("scope") or "").split()
        if "read" not in picked or not set(picked) <= set(ask.scopes):
            return _no(400, "scope", "範囲は「読むだけ」か「読む・書く」です。")
        if not await _call(ctx.windows.is_open, ask.person):
            return _no(403, "window_closed", NOT_OPEN)
        if provider.asks.pop(rid) is not ask:
            return _no(404, "expired", "時間が経ちました。Claude から、もう一度繋いでください。")
        scopes = [s for s in SCOPES if s in picked]
        if not await anyio.to_thread.run_sync(provider.clients.approve, ask.client_id, ask.person):
            return _no(404, "expired", "時間が経ちました。Claude から、もう一度繋いでください。")
        redirect = provider.issue_code(ask, scopes)
        # 一度の「Claude と繋ぐ」で一つの繋ぎ（窓は閉じる）
        await _call(ctx.windows.close, ask.person)
        await _call(ctx.audit, ask.person, "oauth.authorize", "通した: " + " ".join(scopes))
        return JSONResponse({"redirect": redirect}, headers={"Cache-Control": "no-store"})

    routes += [
        Route("/authorize/consent", endpoint=consent, methods=["GET"]),
        Route("/authorize/begin", endpoint=begin, methods=["POST"]),
        Route("/authorize/finish", endpoint=finish, methods=["POST"]),
        Route("/authorize/approve", endpoint=approve, methods=["POST"]),
    ]
    for r in routes:
        app.router.routes.append(Route(r.path, endpoint=_NoStore(r.app), methods=list(r.methods or [])))
    with contextlib.suppress(AttributeError):
        app.state.hold_oauth = provider
    return provider


__all__ = [
    "CALLBACK",
    "HoldAccessToken",
    "HoldOAuthProvider",
    "access_token",
    "issuer",
    "mount",
    "resource_url",
]
