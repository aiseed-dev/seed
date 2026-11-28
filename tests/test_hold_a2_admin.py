# SPDX-License-Identifier: AGPL-3.0-or-later
"""預かりの管理の命令（設計書 §5.27 の 11、12）。A2。"""

from __future__ import annotations

import json
import os
import re

import pytest
from fastapi.testclient import TestClient
from softkey import SoftKey, b64u
from test_hold_a2_app import PUBLIC, URL, app_token, bearer, fake_decode, jpeg, me_login, new_key, send_photos

from seed.hold import admin as A
from seed.hold import receive as RC
from seed.hold.app import create_app
from seed.hold.context import HoldContext
from seed.hold.settings import HoldSettings
from seed.server import passkey as PK


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(RC.D, "decode", fake_decode)
    k = tmp_path / "log-key"
    k.write_bytes(os.urandom(32))
    os.chmod(k, 0o600)
    root = tmp_path / "hold"
    root.mkdir()
    return {
        "SEED_HOLD_ROOT": str(root),
        "SEED_HOLD_URL": PUBLIC,
        "SEED_AUDIT": str(tmp_path / "audit.log"),
        "KAGI_LOG_KEY_FILE": str(k),
    }


def run(env, *argv, answer="") -> tuple[int, list[str], list[str]]:
    out, err = [], []
    code = A.main(list(argv), env=env, ask=lambda _q: answer, out=out.append, err=err.append)
    return code, out, err


def service(env):
    ctx = HoldContext(HoldSettings.from_env(env), env=env, disk_free=lambda: 100 * 1024**3)
    app = create_app(ctx=ctx)
    return app, ctx


def enrol_with(c: TestClient, ctx, code: str) -> tuple[str, SoftKey]:
    key = new_key()
    o = c.post("/api/enrol/options", json={"code": code}).json()
    r = c.post(
        "/api/enrol/verify",
        json={"code": code, "state": o["state"], "credential": key.register(o["options"])},
    )
    assert r.status_code == 200, r.text
    return PK.find(PK.load(ctx.passkeys_path), b64u(key.cred_id))["person"], key


def code_of(out: list[str]) -> str:
    return re.search(r"一度だけ）: (\S+)", out[0]).group(1)


def test_enrol_code_makes_an_account_and_list_shows_no_secrets(env, tmp_path):
    rc, out, _ = run(env, "enrol", "あい")
    assert rc == 0
    code = code_of(out)
    app, ctx = service(env)
    c = TestClient(app, base_url=URL)
    pid, key = enrol_with(c, ctx, code)
    token = app_token(c, key)
    send_photos(c, token, [jpeg()], "- saw: 中身の言葉")
    rc, out, _ = run(env, "list")
    assert rc == 0 and len(out) == 1
    line = out[0]
    assert line.startswith(f"{pid}\tあい\topen\t") and not line.endswith("-")
    text = "\n".join(out)
    assert code not in text and token not in text and "中身の言葉" not in text
    assert code not in (tmp_path / "hold" / "enrol.json").read_text()
    log = (tmp_path / "audit.log").read_text()
    assert code not in log and token not in log
    actions = [json.loads(x)["action"] for x in log.splitlines()]
    assert "admin.enrol" in actions and "admin.list" in actions


def test_suspend_stops_everything_and_unsuspend_brings_it_back(env):
    _rc, out, _ = run(env, "enrol", "あい")
    app, ctx = service(env)
    c = TestClient(app, base_url=URL)
    pid, key = enrol_with(c, ctx, code_of(out))
    token = app_token(c, key)
    mark = me_login(c, key)
    assert run(env, "suspend", pid)[0] == 0
    assert send_photos(c, token, [jpeg()]).status_code == 401
    assert c.post("/api/connect-window", headers=bearer(token)).status_code == 401
    assert c.post("/me/connect", headers={"x-seed-page": mark}).status_code == 401
    o = c.post("/api/login/options", json={}).json()
    r = c.post("/api/login/verify", json={"state": o["state"], "credential": key.login(o["options"])})
    assert r.json()["reason"] == "suspended"
    assert run(env, "list")[1][0].split("\t")[2] == "suspended"
    assert run(env, "unsuspend", pid)[0] == 0
    assert send_photos(c, token, [jpeg()]).status_code == 200
    assert run(env, "usage", pid)[0] == 0


def test_delete_needs_the_word_and_removes_the_account(env):
    _rc, out, _ = run(env, "enrol", "あい")
    app, ctx = service(env)
    c = TestClient(app, base_url=URL)
    pid, key = enrol_with(c, ctx, code_of(out))
    token = app_token(c, key)
    send_photos(c, token, [jpeg()])
    folder = ctx.people.folder(pid)
    rc, out, _ = run(env, "delete", pid, answer="いいえ")
    assert rc == 1 and folder.is_dir()
    rc, out, _ = run(env, "delete", pid, answer=A.CONFIRM)
    assert rc == 0 and not folder.exists()
    assert ctx.people.get(pid)["state"] == "deleted"
    assert PK.rows(ctx.passkeys_path, person=pid) == []
    assert send_photos(c, token, [jpeg()]).status_code == 401
    assert run(env, "delete", pid, "--yes")[0] == 1  # もう消した


def test_delete_with_yes_and_bad_ids(env):
    _rc, out, _ = run(env, "enrol", "あい")
    app, ctx = service(env)
    pid, _key = enrol_with(TestClient(app, base_url=URL), ctx, code_of(out))
    assert run(env, "delete", pid, "--yes")[0] == 0
    assert run(env, "suspend", "../etc")[0] == 2
    assert run(env, "suspend", "a" * 16)[0] == 1


def test_help_says_lost_devices_are_not_handled(capsys):
    with pytest.raises(SystemExit):
        A.main(["--help"], env={})
    assert A.NO_LOST_DEVICE in capsys.readouterr().out.replace("\n", "")
