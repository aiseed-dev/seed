"""検-031 の机の側（2xx だけを通す、開く URL）と、検-040 の机の側（読んだ版の印を返して載せる）。"""

import json

import pytest
from test_kagi_admin import Fake, _client, _dir

from kagi import admin, inventory

SHA = "a" * 64
SHA2 = "b" * 64


def _pending(sha=SHA):
    row = {
        "id": "r2",
        "name": "niji",
        "received": "2026-11-08T09:30:12",
        "markdown": "---\nid: r2\n---\n",
        "photos": [],
    }
    if sha is not None:
        row["sha256"] = sha
    return (200, {"pending": [row], "review": True})


# ---- 2xx だけを通す ----


@pytest.mark.parametrize("status", [301, 302, 304, 307, 308, 100, 199])
def test_non_2xx_empty_is_not_done(tmp_path, status):
    d, env = _dir(tmp_path)

    def t(method, url, headers, body):
        return status, b""

    c = admin.Client(_client(d).conn, t)
    with pytest.raises(admin.AdminError):
        admin.revoke_token(d, c, "a", env=env)
    with pytest.raises(admin.AdminError):
        admin.withdraw_record(d, c, "r1", env=env)
    assert not (d / "audit.log").exists() or (d / "audit.log").read_text("utf-8") == ""


def test_photo_needs_2xx(tmp_path):
    d, _env = _dir(tmp_path)
    c = _client(d)

    def t(method, url, headers, body):
        return 302, b"\xff\xd8\xff\xe0jpeg"

    c.transport = t
    with pytest.raises(admin.AdminError):
        c.pending_photo("r2", "a.jpg")


# ---- 開く URL ----


@pytest.mark.parametrize(
    "url,ok",
    [
        ("https://seed.example/p/r1", True),
        ("https://SEED.example:443/p/r1", True),
        ("http://seed.example/p/r1", False),
        ("https://evil.example/p/r1", False),
        ("https://seed.example.evil.example/p", False),
        ("https://seed.example@evil.example/p", False),
        ("https://seed.example:8443/p", False),
        ("javascript:alert(1)", False),
        ("file:///etc/passwd", False),
        ("", False),
        ("//seed.example/p", False),
    ],
)
def test_open_only_same_https_host(url, ok):
    assert admin.same_site(url, "https://seed.example") is ok


# ---- 載せる（読んだ版の印）----


def test_pending_rows_carry_sha(tmp_path):
    d, _env = _dir(tmp_path)
    rows = admin.pending_rows(
        admin.load_all(_client(d, Fake({("GET", "/api/admin/pending"): _pending()})))["pending"]
    )
    assert rows[0]["sha256"] == SHA
    for bad in (None, "x", "A" * 64, "a" * 63, 5):
        rows = admin.pending_rows([{"id": "r2", "sha256": bad}])
        assert rows[0]["sha256"] == ""


def test_approve_sends_the_sha_shown(tmp_path):
    d, env = _dir(tmp_path)
    fake = Fake({("GET", "/api/admin/pending"): _pending()})
    c = _client(d, fake)
    shown = admin.pending_rows(admin.load_all(c)["pending"])[0]
    # 画面を出した後にサーバーの版が変わっても、返すのは画面に出した印
    fake.routes[("GET", "/api/admin/pending")] = _pending(SHA2)
    assert admin.approve_record(d, c, shown["id"], shown["sha256"], env=env) is None
    method, path, _h, body = fake.calls[-1]
    assert (method, path, body) == ("POST", "/api/admin/pending/r2/approve", {"sha256": SHA})
    recs = [json.loads(x) for x in (d / "audit.log").read_text("utf-8").splitlines()]
    assert [r["action"] for r in recs] == ["seed.approve"]


def test_approve_changed_409(tmp_path):
    d, env = _dir(tmp_path)
    fake = Fake({("POST", "/api/admin/pending/r2/approve"): (409, {"detail": "changed"})})
    c = _client(d, fake)
    with pytest.raises(admin.Changed) as e:
        admin.approve_record(d, c, "r2", SHA, env=env)
    assert "読んだ後に中身が変わりました" in str(e.value) and "もう一度読んでください" in str(e.value)
    assert isinstance(e.value, admin.AdminError)
    assert not (d / "audit.log").exists()


def test_approve_bad_sha_400(tmp_path):
    d, env = _dir(tmp_path)
    fake = Fake({("POST", "/api/admin/pending/r2/approve"): (400, {"detail": "bad_sha"})})
    with pytest.raises(admin.AdminError):
        admin.approve_record(d, _client(d, fake), "r2", SHA, env=env)


def test_old_server_without_sha_never_approves(tmp_path):
    d, env = _dir(tmp_path)
    fake = Fake({("GET", "/api/admin/pending"): _pending(None)})
    c = _client(d, fake)
    shown = admin.pending_rows(admin.load_all(c)["pending"])[0]
    assert shown["sha256"] == ""
    n = len(fake.calls)
    with pytest.raises(inventory.Refused) as e:
        admin.approve_record(d, c, shown["id"], shown["sha256"], env=env)
    assert "サーバーを新しく" in str(e.value)
    assert len(fake.calls) == n  # サーバーへは送らない
    assert admin.OLD_SERVER_NO_SHA and "サーバーを新しく" in admin.OLD_SERVER_NO_SHA
