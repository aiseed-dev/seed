"""パスキーの受け取りコード（設計書 §5.22）: 招待コードの欄に打った数字 8 桁を token に替える。"""

import asyncio
import json

import httpx
import pytest
from test_app import App, FakePage, form_fields, texts

from seed import client
from seed.app import talk
from seed.client import Client, ClientError

CODE = "12345678"
TOKEN = "tok-from-claim-0001"
OK = {"token": TOKEN, "name": "はなこ", "scopes": ["member"], "expires": "2027-02-01"}


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def app(seedfolder):
    a = App(FakePage(), str(seedfolder))
    a.lang = "ja"
    a.settings.server_url = "http://seed.test"
    a.page.queued = []
    a.page.run_task = lambda fn, *args: a.page.queued.append((fn, args))  # 走らせずに溜める
    return a


@pytest.fixture
def server(monkeypatch):
    """claim の口の偽物。calls に (方法, 番地, 本文) が溜まる。answer を差し替えて答えを変える。"""
    calls: list = []
    box = {"answer": (200, OK)}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url), request.content.decode()))
        status, body = box["answer"]
        return httpx.Response(status, json=body)

    real = client.Client

    def factory(url, token, lang="en", **kw):
        return real(url, token, lang, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(client, "Client", factory)
    monkeypatch.setattr(client, "_HOME", {})
    calls_box = type("S", (), {})()
    calls_box.calls = calls
    calls_box.box = box
    return calls_box


def test_is_pickup():
    assert client.is_pickup("12345678")
    assert client.is_pickup(" 1234 5678 ")
    assert client.is_pickup("1234-5678")
    assert not client.is_pickup("123456")
    assert not client.is_pickup("1234567")
    assert not client.is_pickup("123456789")
    assert not client.is_pickup("1234abcd")
    assert not client.is_pickup("")


def test_claim_sends_code_in_body_only():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=OK)

    c = Client("http://seed.test", "", "ja", transport=httpx.MockTransport(handler))
    assert c.claim("1234-5678")["token"] == TOKEN
    r = seen[0]
    assert r.method == "POST" and r.url.path == "/api/passkey/claim"
    assert json.loads(r.content) == {"code": CODE}
    assert CODE not in str(r.url) and not r.url.query
    assert "authorization" not in r.headers


@pytest.mark.parametrize(
    ("status", "body", "word"),
    [
        (403, {"error": "claim_rejected"}, "claim_rejected"),
        (429, {"error": "too_many_tries", "detail": "x"}, "server_tries"),
        (503, {"error": "passkey_unavailable"}, "passkey_unavailable"),
        (503, {"error": "paused"}, "server_paused"),
        (404, {"error": "not_found"}, "server_not_found"),
    ],
)
def test_claim_errors(status, body, word):
    c = Client(
        "http://seed.test",
        "",
        "ja",
        transport=httpx.MockTransport(lambda r: httpx.Response(status, json=body)),
    )
    with pytest.raises(ClientError) as e:
        c.claim(CODE)
    assert e.value.word == word


def test_take_invite_claims_and_stores_the_token_only(app, server, seedfolder):
    app.state["await_invite"] = True
    run(talk.take_invite(app, " 1234 5678 "))
    assert app.settings.invite == TOKEN
    assert not app.state["await_invite"]
    last = app.state["talk"][-1]["text"]
    assert "はなこ" in last and "2027-02-01" in last and "パスキーで入りました" in last
    assert not any(CODE in str(i) or TOKEN in str(i) for i in app.state["talk"])
    assert not any(CODE in w or TOKEN in w for w in texts(talk.view(app)))
    assert CODE not in (seedfolder / "seed.toml").read_text(encoding="utf-8")
    assert all(CODE not in url for _, url, _ in server.calls)
    assert json.loads(server.calls[0][2]) == {"code": CODE}


def test_take_invite_rejected_stores_nothing(app, server):
    server.box["answer"] = (403, {"error": "claim_rejected"})
    app.state["await_invite"] = True
    run(talk.take_invite(app, CODE))
    assert not app.settings.invite
    assert app.state["talk"][-1]["text"] == app.t("claim_rejected")
    assert "/login" in app.t("claim_rejected") and "5" in app.t("claim_rejected")
    assert not any(CODE in str(i) for i in app.state["talk"])


def test_take_invite_too_many_tries(app, server):
    server.box["answer"] = (429, {"error": "too_many_tries", "detail": "wait"})
    run(talk.take_invite(app, CODE))
    assert not app.settings.invite
    assert app.t("server_tries") in app.state["talk"][-1]["text"]


@pytest.mark.parametrize("answer", [(404, {"error": "not_found"}), (503, {"error": "passkey_unavailable"})])
def test_take_invite_falls_back_to_the_typed_code(app, server, answer):
    server.box["answer"] = answer
    run(talk.take_invite(app, CODE))
    assert app.settings.invite == CODE
    assert app.state["talk"][-1]["text"] == app.t("talk_invite_set")


def test_take_invite_network_error_stores_nothing(app, monkeypatch):
    def boom(request):
        raise httpx.ConnectError("down")

    real = client.Client
    monkeypatch.setattr(
        client,
        "Client",
        lambda u, t, lang="en", **kw: real(u, t, lang, transport=httpx.MockTransport(boom), **kw),
    )
    run(talk.take_invite(app, CODE))
    assert not app.settings.invite
    assert "届きません" in app.state["talk"][-1]["text"]


def test_family_code_never_claims(app, server):
    app.state["await_invite"] = True
    app.state["invite_digits"] = True
    run(talk.take_invite(app, "12345678"))  # 家のサーバーを待つ間は、8 桁でも替えに行かない
    # 家の PC の招待コード（home_invite）に入り、外のサーバーの招待コードには触らない（設計書 §5.34 の 2）
    assert server.calls == [] and app.settings.home_invite == CODE and not app.settings.invite


def test_six_digits_and_other_codes_never_claim(app, server):
    run(talk.take_invite(app, "483271"))
    assert app.settings.invite == "483271"
    run(talk.take_invite(app, "inv-secret-0042"))
    assert app.settings.invite == "inv-secret-0042"
    assert server.calls == []


def test_known_home_never_claims(app, server):
    client._HOME["http://seed.test"] = True
    run(talk.take_invite(app, CODE))
    assert server.calls == [] and app.settings.invite == CODE


def form(app):
    app.show_settings()
    dlg = app.page.dialogs[-1]

    _url, invite, _key = form_fields(app, dlg)
    return dlg, invite


def test_settings_form_claims_and_stores_the_token(app, server):
    dlg, invite = form(app)
    invite.value = "1234-5678"
    run(dlg.actions[-1].on_click(None))  # 保存（閉じ終わってから作り直す）
    assert invite.value == ""  # 値を部品に残さない
    fn, args = next(q for q in app.page.queued if q[0].__name__ == "save_claim")
    run(fn(*args))
    assert app.settings.invite == TOKEN
    assert all(CODE not in u for _, u, _ in server.calls)


def test_settings_form_claim_closes_before_the_screen_is_rebuilt(app, server):
    """替えが通った後も、歯車の窓が閉じ終わってから作り直す（先に作り直すと Web で窓が残る）。"""
    dlg, invite = form(app)
    invite.value = CODE
    run(dlg.actions[-1].on_click(None))
    fn, args = next(q for q in app.page.queued if q[0].__name__ == "save_claim")
    seen: list = []
    real = app.refresh

    def refresh() -> None:
        seen.append(dlg in app.page.shown)
        real()

    app.refresh = refresh
    run(fn(*args))
    assert app.settings.invite == TOKEN
    assert seen == [False] and dlg not in app.page.shown and app.page.stuck == []


def test_settings_form_rejected_saves_nothing(app, server):
    server.box["answer"] = (403, {"error": "claim_rejected"})
    dlg, invite = form(app)
    invite.value = CODE
    run(dlg.actions[-1].on_click(None))  # 保存（閉じ終わってから作り直す）
    fn, args = next(q for q in app.page.queued if q[0].__name__ == "save_claim")
    run(fn(*args))
    assert not app.settings.invite


def test_settings_form_six_digits_is_saved_as_before(app, server):
    dlg, invite = form(app)
    invite.value = "483 271"
    run(dlg.actions[-1].on_click(None))  # 保存（閉じ終わってから作り直す）
    assert (
        app.settings.invite == "483271"
        and server.calls == []
        and not any(a[0].__name__ == "save_claim" for a in app.page.queued)
    )
