"""B（預かりの OAuth と MCP）のテストの道具。テストは無い。

A2 の HoldContext・Sign・窓が出来るまでの、取り決めの名の形の小さな作り物（ctx.settings、ctx.people、ctx.tokens、
ctx.passkeys_path、ctx.sign.begin/finish、ctx.windows.open/is_open/close、ctx.audit）。
Sign はテスト用のソフトのパスキー（tests/softkey.py）の答えを、passkey.verify_login で本当に確かめる。
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient
from softkey import SoftKey

from seed.hold import mcp as HM
from seed.hold import oauth as HO
from seed.hold.people import People
from seed.hold.settings import HoldSettings
from seed.hold.tokens import HoldTokens
from seed.server import passkey as PK

URL = "https://hold.test"
RP_ID = "hold.test"
CALLBACK = HO.CALLBACK
RESOURCE = URL + "/mcp"


class FakeSign:
    """取り決めの Sign の形。問いの値を bind と一緒に覚え、finish で同じ bind か、一度だけかを見る。"""

    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.states: dict[str, tuple[str, bytes, dict]] = {}

    def begin(self, purpose: str, bind: dict[str, str], *, ip: str = "") -> tuple[str, dict]:
        options, challenge = PK.login_options(RP_ID)
        sid = secrets.token_urlsafe(16)
        self.states[sid] = (purpose, challenge, dict(bind))
        return sid, options

    def finish(self, state_id: str, credential: dict, bind: dict[str, str], *, ip: str = "") -> str:
        got = self.states.pop(state_id, None)  # 一度だけ
        if got is None:
            raise PK.Rejected("state")
        _purpose, challenge, kept = got
        if kept != dict(bind):
            raise PK.Rejected("bind")
        cid = PK.credential_id(credential)
        if cid is None:
            raise PK.Rejected("form")
        entry, why = self.ctx.people.passkey(PK.PasskeyBook(self.ctx.passkeys_path), cid)
        if entry is None:
            raise PK.Rejected(why)
        count = PK.verify_login(credential, challenge, RP_ID, URL, entry)
        PK.touch(self.ctx.passkeys_path, cid, count)
        return entry["person"]


class FakeWindows:
    def __init__(self) -> None:
        self.until: dict[str, float] = {}

    def open(self, person: str) -> None:
        self.until[person] = time.time() + 600

    def is_open(self, person: str) -> bool:
        return self.until.get(person, 0) > time.time()

    def close(self, person: str) -> None:
        self.until.pop(person, None)


def make_ctx(tmp_path):
    root = tmp_path / "hold"
    root.mkdir()
    settings = HoldSettings(root=root, public_url=URL)
    settings.make_dirs()
    people = People(settings)
    ctx = SimpleNamespace(
        settings=settings,
        people=people,
        tokens=HoldTokens(settings, people),
        passkeys_path=settings.passkeys_file,
        windows=FakeWindows(),
        audits=[],
    )
    ctx.sign = FakeSign(ctx)
    ctx.audit = lambda person, action, detail: ctx.audits.append((person, action, detail))
    return ctx


def make_app(ctx):
    app = FastAPI()
    HO.mount(app, ctx)
    HM.mount(app, ctx)
    return app


def client(app) -> TestClient:
    return TestClient(app, base_url=URL)


def new_person(ctx, nick: str = "はたけ") -> tuple[str, SoftKey]:
    """人とパスキー（ソフトの鍵）を作る。人のフォルダーは people.create が作る。"""
    pid = ctx.people.create(nick)
    key = SoftKey(origin=URL, rp_id=RP_ID)
    user = PK.person_handle(pid)
    options, challenge = PK.registration_options(RP_ID, "seed", nick, user, [])
    got = PK.verify_registration(key.register(options), challenge, RP_ID, URL)
    PK.add(ctx.passkeys_path, nick, [], got["id"], got["public_key"], got["sign_count"], user, person=pid)
    return pid, key


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def register(c: TestClient, **over) -> str:
    body = {
        "redirect_uris": [CALLBACK],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "client_name": "Claude",
        **over,
    }
    r = c.post("/register", json=body)
    assert r.status_code == 201, r.text
    return r.json()["client_id"]


def authorize(c: TestClient, client_id: str, challenge: str, scope: str = "read write", **over):
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "st-" + secrets.token_hex(4),
        "scope": scope,
        "resource": RESOURCE,
        **over,
    }
    return c.get("/authorize", params=params, follow_redirects=False)


def rid_of(r) -> str:
    assert r.status_code == 302, r.text
    loc = r.headers["location"]
    assert loc.startswith(URL + "/authorize/consent?r="), loc
    return parse_qs(urlsplit(loc).query)["r"][0]


def passkey_step(c: TestClient, rid: str, key: SoftKey, other_rid: str | None = None):
    """頁のパスキーの手。begin は rid で、finish は other_rid（無ければ rid）で送る。finish の答えを返す。"""
    b = c.post("/authorize/begin", json={"r": rid})
    assert b.status_code == 200, b.text
    cred = key.login(b.json()["options"])
    return c.post(
        "/authorize/finish", json={"r": other_rid or rid, "state": b.json()["state"], "credential": cred}
    )


def code_of(redirect: str) -> str:
    assert redirect.startswith(CALLBACK + "?"), redirect
    return parse_qs(urlsplit(redirect).query)["code"][0]


def connect(c: TestClient, ctx, pid: str, key: SoftKey, scope: str = "read write") -> dict:
    """登録から token までの一通り。{"client_id", "access", "refresh", "verifier"}。"""
    ctx.windows.open(pid)
    cid = register(c)
    verifier, challenge = pkce()
    rid = rid_of(authorize(c, cid, challenge))
    f = passkey_step(c, rid, key)
    assert f.status_code == 200, f.text
    a = c.post("/authorize/approve", json={"r": rid, "grant": f.json()["grant"], "scope": scope})
    assert a.status_code == 200, a.text
    code = code_of(a.json()["redirect"])
    t = token(c, cid, code, verifier)
    assert t.status_code == 200, t.text
    return {"client_id": cid, "access": t.json()["access_token"], "refresh": t.json()["refresh_token"]}


def token(c: TestClient, cid: str, code: str, verifier: str, **over):
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": CALLBACK,
        "client_id": cid,
        "code_verifier": verifier,
        "resource": RESOURCE,
        **over,
    }
    return c.post("/token", data=data)


def refresh(c: TestClient, cid: str, raw: str):
    return c.post("/token", data={"grant_type": "refresh_token", "refresh_token": raw, "client_id": cid})


def rpc(c: TestClient, access: str | None, method: str, params: dict | None = None, rid: int = 1):
    headers = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
    if access:
        headers["authorization"] = f"Bearer {access}"
    body = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}
    return c.post("/mcp", content=json.dumps(body), headers=headers)


def call_tool(c: TestClient, access: str, name: str, args: dict | None = None) -> dict:
    """道具を呼んで、JSON-RPC の result を返す（isError と content）。"""
    r = rpc(c, access, "tools/call", {"name": name, "arguments": args or {}})
    assert r.status_code == 200, r.text
    got = r.json()
    assert "result" in got, got
    return got["result"]


def text_of(result: dict) -> str:
    return "\n".join(x.get("text", "") for x in result.get("content", []) if x.get("type") == "text")
