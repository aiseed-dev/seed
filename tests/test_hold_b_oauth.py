"""預かりの connector の入り方（OAuth。設計書 §5.27 の 16〜18）。hold/oauth.py。

パスキーは tests/softkey.py のソフトの鍵、Sign・窓・記録は test_hold_b_kit の作り物（取り決めの名の形）。
"""

from __future__ import annotations

import json

import pytest
from test_hold_b_kit import (
    CALLBACK,
    RESOURCE,
    URL,
    authorize,
    client,
    code_of,
    connect,
    make_app,
    make_ctx,
    new_person,
    passkey_step,
    pkce,
    refresh,
    register,
    rid_of,
    rpc,
    token,
)

from seed.hold import oauth as HO
from seed.hold import tokens as T


@pytest.fixture
def hold(tmp_path):
    ctx = make_ctx(tmp_path)
    app = make_app(ctx)
    with client(app) as c:
        yield ctx, c


# ---------------------------------------------------------------- 16 登録と戻り先


def test_register_refuses_other_redirect(hold):
    ctx, c = hold
    for uris in (
        ["https://evil.example/cb"],
        [CALLBACK, "https://evil.example/cb"],
        [CALLBACK + "/"],
        ["https://claude.ai/api/mcp/auth_callback?x=1"],
        ["http://localhost:3118/callback"],
    ):
        r = c.post(
            "/register",
            json={"redirect_uris": uris, "token_endpoint_auth_method": "none", "client_name": "x"},
        )
        assert r.status_code == 400, uris
        assert r.json()["error"] == "invalid_redirect_uri", uris
    assert (
        not (ctx.settings.root / HO.CLIENTS_FILE).exists()
        or "evil" not in (ctx.settings.root / HO.CLIENTS_FILE).read_text()
    )


def test_register_refuses_client_with_secret(hold):
    _, c = hold
    for method in ("client_secret_post", "client_secret_basic", None):
        body = {"redirect_uris": [CALLBACK], "client_name": "x"}
        if method:
            body["token_endpoint_auth_method"] = method
        r = c.post("/register", json=body)
        assert r.status_code == 400, method
        assert r.json()["error"] == "invalid_client_metadata"


def test_register_ok_and_metadata(hold):
    _, c = hold
    r = c.post(
        "/register",
        json={"redirect_uris": [CALLBACK], "token_endpoint_auth_method": "none", "client_name": "Claude"},
    )
    assert r.status_code == 201
    assert r.json().get("client_secret") is None
    assert r.headers["cache-control"] == "no-store"
    m = c.get("/.well-known/oauth-authorization-server")
    assert m.status_code == 200 and m.headers["cache-control"] == "no-store"
    meta = m.json()
    assert meta["issuer"] == URL
    assert meta["token_endpoint_auth_methods_supported"] == ["none"]
    assert meta["code_challenge_methods_supported"] == ["S256"]
    assert meta["scopes_supported"] == ["read", "write"]
    for path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"):
        p = c.get(path)
        assert p.status_code == 200 and p.headers["cache-control"] == "no-store"
        assert p.json()["resource"] == RESOURCE
        assert p.json()["authorization_servers"] == [URL]
        assert p.json()["scopes_supported"] == ["read", "write"]


def test_register_refuses_too_large(hold):
    _, c = hold
    base = {"redirect_uris": [CALLBACK], "token_endpoint_auth_method": "none"}
    assert c.post("/register", json={**base, "client_name": "x" * 101}).status_code == 400
    assert c.post("/register", json={**base, "contacts": ["a" * 5000]}).status_code == 400


def test_authorize_refuses_client_with_other_redirect_without_passkey(hold):
    """台帳に戻り先の違う客が入っていても、/authorize はパスキーの問いを出さずに断る。"""
    ctx, c = hold
    pid, _key = new_person(ctx)
    ctx.windows.open(pid)
    cid = register(c)
    path = ctx.settings.root / HO.CLIENTS_FILE
    data = json.loads(path.read_text())
    data["clients"][cid]["info"]["redirect_uris"] = ["https://evil.example/cb"]
    path.write_text(json.dumps(data))
    _, challenge = pkce()
    for redirect in ("https://evil.example/cb", CALLBACK):
        r = authorize(c, cid, challenge, redirect_uri=redirect)
        assert r.status_code == 400, redirect
        assert "evil" not in r.headers.get("location", "")
    assert len(ctx.sign.states) == 0  # 問いは出ていない


def test_authorize_refuses_other_resource(hold):
    _ctx, c = hold
    cid = register(c)
    _, challenge = pkce()
    r = authorize(c, cid, challenge, resource="https://evil.example/mcp")
    assert r.status_code == 302
    assert "error=invalid_target" in r.headers["location"]
    assert "code=" not in r.headers["location"]


# ---------------------------------------------------------------- 17 窓、パスキー、本人が押す


def test_full_flow_gives_connector_token(hold):
    ctx, c = hold
    pid, key = new_person(ctx)
    got = connect(c, ctx, pid, key)
    info = ctx.tokens.check(got["access"], T.CONNECTOR)
    assert info is not None and info.person == pid and info.scope == {"read", "write"}
    assert info.client_id == got["client_id"]
    assert not ctx.windows.is_open(pid)  # 一度の「繋ぐ」で一つ
    actions = [a for p, a, _ in ctx.audits if p == pid]
    assert "oauth.authorize" in actions and "oauth.connect" in actions
    assert not any(got["access"] in d or got["refresh"] in d for _, _, d in ctx.audits)


def test_no_code_when_window_closed(hold):
    ctx, c = hold
    _pid, key = new_person(ctx)
    cid = register(c)
    _, challenge = pkce()
    rid = rid_of(authorize(c, cid, challenge))
    f = passkey_step(c, rid, key)
    assert f.status_code == 403
    assert f.json()["error"] == "window_closed"
    assert "Claude と繋ぐ" in f.json()["detail"]
    assert "grant" not in f.json() and "code" not in f.text
    a = c.post("/authorize/approve", json={"r": rid, "grant": "x", "scope": "read"})
    assert a.status_code == 403 and "redirect" not in a.json()


def test_no_code_before_person_presses(hold):
    """パスキーの後の答えにはコードが無い。押す口は、パスキーの後の印（grant）が無いと断る。"""
    ctx, c = hold
    pid, key = new_person(ctx)
    ctx.windows.open(pid)
    cid = register(c)
    _, challenge = pkce()
    rid = rid_of(authorize(c, cid, challenge))
    a = c.post("/authorize/approve", json={"r": rid, "grant": "", "scope": "read"})
    assert a.status_code == 403
    f = passkey_step(c, rid, key)
    assert f.status_code == 200
    assert set(f.json()) == {"grant", "scopes"}
    assert CALLBACK not in f.text
    bad = c.post("/authorize/approve", json={"r": rid, "grant": "nope", "scope": "read"})
    assert bad.status_code == 403
    wide = c.post("/authorize/approve", json={"r": rid, "grant": f.json()["grant"], "scope": "write"})
    assert wide.status_code == 400  # read の無い範囲は無い
    ok = c.post("/authorize/approve", json={"r": rid, "grant": f.json()["grant"], "scope": "read"})
    assert ok.status_code == 200
    assert code_of(ok.json()["redirect"])


@pytest.mark.parametrize("what", ["client", "scope", "pkce", "state"])
def test_passkey_answer_bound_to_the_request(hold, what):
    """別の許し（別の客・範囲・PKCE の値・state）の問いの答えでは、コードの手前の印が出ない。"""
    ctx, c = hold
    pid, key = new_person(ctx)
    ctx.windows.open(pid)
    cid = register(c)
    _, challenge = pkce()
    rid1 = rid_of(authorize(c, cid, challenge, state="s1"))
    if what == "client":
        rid2 = rid_of(authorize(c, register(c), challenge, state="s1"))
    elif what == "scope":
        rid2 = rid_of(authorize(c, cid, challenge, scope="read", state="s1"))
    elif what == "pkce":
        rid2 = rid_of(authorize(c, cid, pkce()[1], state="s1"))
    else:
        rid2 = rid_of(authorize(c, cid, challenge, state="s2"))
    f = passkey_step(c, rid1, key, other_rid=rid2)
    assert f.status_code == 403
    assert "grant" not in f.json()


def test_passkey_state_used_once(hold):
    ctx, c = hold
    pid, key = new_person(ctx)
    ctx.windows.open(pid)
    cid = register(c)
    _, challenge = pkce()
    rid = rid_of(authorize(c, cid, challenge))
    b = c.post("/authorize/begin", json={"r": rid})
    cred = key.login(b.json()["options"])
    ctx.windows.close(pid)
    first = c.post("/authorize/finish", json={"r": rid, "state": b.json()["state"], "credential": cred})
    assert first.status_code == 403
    ctx.windows.open(pid)
    again = c.post("/authorize/finish", json={"r": rid, "state": b.json()["state"], "credential": cred})
    assert again.status_code == 403  # 問いは一度だけ


def test_consent_page_has_no_frames_and_no_store(hold):
    _ctx, c = hold
    cid = register(c)
    _, challenge = pkce()
    rid = rid_of(authorize(c, cid, challenge))
    p = c.get("/authorize/consent", params={"r": rid})
    assert p.status_code == 200
    assert "frame-ancestors 'none'" in p.headers["content-security-policy"]
    assert p.headers["cache-control"] == "no-store"
    assert "Claude に、あなたの記録を渡します" in p.text
    assert "読むだけ" in p.text and "読む・書く" in p.text
    assert c.get("/authorize/consent", params={"r": "nope"}).status_code == 404


def test_consent_refuses_cross_origin_post(hold):
    ctx, c = hold
    cid = register(c)
    _, challenge = pkce()
    rid = rid_of(authorize(c, cid, challenge))
    r = c.post("/authorize/begin", json={"r": rid}, headers={"origin": "https://evil.example"})
    assert r.status_code == 404
    assert len(ctx.sign.states) == 0


# ---------------------------------------------------------------- 18 コードと token


def _code(c, ctx, pid, key, scope="read write"):
    ctx.windows.open(pid)
    cid = register(c)
    verifier, challenge = pkce()
    rid = rid_of(authorize(c, cid, challenge))
    f = passkey_step(c, rid, key)
    a = c.post("/authorize/approve", json={"r": rid, "grant": f.json()["grant"], "scope": scope})
    return cid, verifier, code_of(a.json()["redirect"])


def test_code_once(hold):
    ctx, c = hold
    pid, key = new_person(ctx)
    cid, verifier, code = _code(c, ctx, pid, key)
    assert token(c, cid, code, verifier).status_code == 200
    again = token(c, cid, code, verifier)
    assert again.status_code == 400 and again.json()["error"] == "invalid_grant"


def test_code_expires_after_a_minute(hold, monkeypatch):
    ctx, c = hold
    pid, key = new_person(ctx)
    cid, verifier, code = _code(c, ctx, pid, key)
    provider = c.app.state.hold_oauth
    now = provider.clock()
    monkeypatch.setattr(provider, "clock", lambda: now + HO.CODE_LIFE + 1)
    r = token(c, cid, code, verifier)
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


def test_pkce_mismatch_refused_and_code_burnt(hold):
    ctx, c = hold
    pid, key = new_person(ctx)
    cid, verifier, code = _code(c, ctx, pid, key)
    r = token(c, cid, code, pkce()[0])
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    assert token(c, cid, code, verifier).status_code == 400  # 一度読んだコードはもう使えない


def test_code_for_other_client_refused(hold):
    ctx, c = hold
    pid, key = new_person(ctx)
    _cid, verifier, code = _code(c, ctx, pid, key)
    other = register(c)
    assert token(c, other, code, verifier).status_code == 400


def test_token_with_other_resource_refused_at_mcp(hold, monkeypatch):
    """/mcp は resource が預かりの /mcp でない token を断る（validate_token_resource）。"""
    ctx, c = hold
    pid, key = new_person(ctx)
    got = connect(c, ctx, pid, key)
    assert rpc(c, got["access"], "tools/list").status_code == 200
    import seed.hold.mcp as HM

    real = HO.access_token

    def elsewhere(ctx_, raw):
        t = real(ctx_, raw)
        return t.model_copy(update={"resource": "https://other.example/mcp"}) if t else None

    monkeypatch.setattr(HM, "access_token", elsewhere)
    assert rpc(c, got["access"], "tools/list").status_code == 401


def test_exchange_refuses_code_with_other_resource(hold):
    ctx, c = hold
    pid, key = new_person(ctx)
    cid, verifier, code = _code(c, ctx, pid, key)
    provider = c.app.state.hold_oauth
    entry = next(iter(provider._codes.values()))
    entry.resource = "https://other.example/mcp"
    r = token(c, cid, code, verifier)
    assert r.status_code == 400 and r.json()["error"] == "invalid_target"


def test_refresh_rotates_and_reuse_kills_family(hold, monkeypatch):
    ctx, c = hold
    pid, key = new_person(ctx)
    got = connect(c, ctx, pid, key)
    r1 = refresh(c, got["client_id"], got["refresh"])
    assert r1.status_code == 200, r1.text
    new_access, new_refresh = r1.json()["access_token"], r1.json()["refresh_token"]
    assert new_refresh != got["refresh"] and new_access != got["access"]
    # 30 秒の外で古い物がもう一度来たら、その繋ぎの token を全部取り消す
    clock = ctx.tokens.clock
    monkeypatch.setattr(ctx.tokens, "clock", lambda: clock() + T.GRACE + 1)
    r2 = refresh(c, got["client_id"], got["refresh"])
    assert r2.status_code == 400 and r2.json()["error"] == "invalid_grant"
    assert ctx.tokens.check(new_access, T.CONNECTOR) is None
    assert refresh(c, got["client_id"], new_refresh).status_code == 400


def test_refresh_grace_returns_same_pair(hold):
    ctx, c = hold
    pid, key = new_person(ctx)
    got = connect(c, ctx, pid, key)
    r1 = refresh(c, got["client_id"], got["refresh"])
    r2 = refresh(c, got["client_id"], got["refresh"])
    assert r2.status_code == 200
    assert r2.json()["refresh_token"] == r1.json()["refresh_token"]


def test_refresh_by_other_client_refused(hold):
    ctx, c = hold
    pid, key = new_person(ctx)
    got = connect(c, ctx, pid, key)
    assert refresh(c, register(c), got["refresh"]).status_code == 400


def test_revoke_kills_the_connection(hold):
    ctx, c = hold
    pid, key = new_person(ctx)
    got = connect(c, ctx, pid, key)
    # mcp 2.3.0 の取り消しの口は client_secret の欄を要る（秘密を持たない客は空で送る）
    r = c.post("/revoke", data={"token": got["access"], "client_id": got["client_id"], "client_secret": ""})
    assert r.status_code == 200
    assert ctx.tokens.check(got["access"], T.CONNECTOR) is None
    assert refresh(c, got["client_id"], got["refresh"]).status_code == 400


def test_unapproved_client_expires(hold, monkeypatch):
    _ctx, c = hold
    cid = register(c)
    provider = c.app.state.hold_oauth
    now = provider.clock()
    monkeypatch.setattr(provider.clients, "clock", lambda: now + HO.PENDING_LIFE + 1)
    _, challenge = pkce()
    r = authorize(c, cid, challenge)
    assert r.status_code == 400  # 知らない客


def test_client_cap_does_not_stop_connected_people(hold, monkeypatch):
    """登録で上限を埋められても、繋いでいる人の作り直しと /mcp は止まらない。"""
    ctx, c = hold
    pid, key = new_person(ctx)
    got = connect(c, ctx, pid, key)
    monkeypatch.setattr(HO, "PENDING_MAX", 3)
    for _ in range(3):
        register(c)
    r = c.post("/register", json={"redirect_uris": [CALLBACK], "token_endpoint_auth_method": "none"})
    assert r.status_code == 400  # 上限
    rf = refresh(c, got["client_id"], got["refresh"])
    assert rf.status_code == 200, rf.text
    assert rpc(c, rf.json()["access_token"], "tools/list").status_code == 200


def test_app_token_cannot_be_used_as_refresh_or_at_token(hold):
    ctx, c = hold
    pid, _key = new_person(ctx)
    app_token = ctx.tokens.issue(pid, T.APP, ["read", "write"])
    cid = register(c)
    assert refresh(c, cid, app_token).status_code == 400


# ---------------------------------------------------------------- 14 間違いの数え（本物の HoldContext と Sign）


def test_repeated_passkey_failures_from_one_address_stop_with_tries(tmp_path):
    """同じ番地から間違いを重ねると、Sign が Rejected("tries") で止め、本人の正しい答えでもコードが出ない。
    別の番地の人は止まらない（番地を Sign に渡している）。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from softkey import SoftKey
    from test_hold_b_kit import RP_ID

    from seed.hold.context import IP_TRIES, HoldContext
    from seed.hold.settings import HoldSettings
    from seed.server import passkey as PK

    root = tmp_path / "hold"
    root.mkdir()
    ctx = HoldContext(HoldSettings(root=root, public_url=URL))
    assert ctx.passkey_ready()
    app = FastAPI()
    HO.mount(app, ctx)  # /mcp は足さない（二つの客の起こしで、MCP の部品は一度しか起きない）
    pid, key = new_person(ctx)
    ctx.windows.open(pid)
    stranger = SoftKey(origin=URL, rp_id=RP_ID)  # 登録していない鍵（間違いに数える）
    stranger.user = PK.unb64u(PK.person_handle(pid))
    with (
        TestClient(app, base_url=URL, client=("198.51.100.7", 40000)) as c,
        TestClient(app, base_url=URL, client=("203.0.113.9", 40000)) as other,
    ):
        cid = register(c)
        _, challenge = pkce()
        for _ in range(IP_TRIES):
            rid = rid_of(authorize(c, cid, challenge))
            f = passkey_step(c, rid, stranger)
            assert f.status_code == 403
        rid = rid_of(authorize(c, cid, challenge))
        b = c.post("/authorize/begin", json={"r": rid})
        assert b.status_code == 429 and b.json()["error"] == "too_many_tries"
        assert c.post("/authorize/approve", json={"r": rid, "grant": "", "scope": "read"}).status_code == 403
        # 別の番地の本人は通る
        rid2 = rid_of(authorize(other, cid, challenge))
        f2 = passkey_step(other, rid2, key)
        assert f2.status_code == 200, f2.text
        assert ctx.tries.blocked("198.51.100.7") > 0
        assert ctx.tries.blocked("203.0.113.9") == 0
