"""端から端まで（検-098 の 12）。本物の create_app と HoldContext（本物の Sign、Windows、token の台帳）で、
登録用のコードでパスキーを作る → アプリが入って token を受け取る → 窓を開ける → Claude が客を登録して
/authorize → パスキー → 本人が押す → token → /mcp の道具、を通す。パスキーは tests/softkey.py。
"""

from __future__ import annotations

import hashlib
import secrets

from softkey import SoftKey
from test_hold_b_kit import (
    RP_ID,
    URL,
    authorize,
    call_tool,
    client,
    code_of,
    pkce,
    refresh,
    register,
    rid_of,
    rpc,
    text_of,
    token,
)

from seed import records as R
from seed.hold import enrol as E
from seed.hold import tokens as T
from seed.hold.app import create_app
from seed.hold.context import HoldContext
from seed.hold.settings import HoldSettings


def test_enrol_to_mcp_tools_end_to_end(tmp_path):
    root = tmp_path / "hold"
    root.mkdir()
    # https の預かりは解く役の口が要る（検-106）。この試しでは写真を送らないので、口は在る形だけ
    ctx = HoldContext(HoldSettings(root=root, public_url=URL, decoder=tmp_path / "decode.sock"))
    app = create_app(ctx=ctx)
    key = SoftKey(origin=URL, rp_id=RP_ID)
    with client(app) as c:
        # 登録用のコードでパスキーを作る（新しい口座）
        code = E.issue_enrol_code(ctx.settings, "はたけ")
        o = c.post("/api/enrol/options", json={"code": code})
        assert o.status_code == 200, o.text
        v = c.post(
            "/api/enrol/verify",
            json={"code": code, "state": o.json()["state"], "credential": key.register(o.json()["options"])},
        )
        assert v.status_code == 200, v.text

        # アプリが入って、受け取りコードでアプリの token を受け取る
        device = secrets.token_hex(32)
        d = hashlib.sha256(device.encode()).hexdigest()
        lo = c.post("/api/login/options", json={"d": d})
        assert lo.status_code == 200, lo.text
        lv = c.post(
            "/api/login/verify",
            json={"d": d, "state": lo.json()["state"], "credential": key.login(lo.json()["options"])},
        )
        assert lv.status_code == 200, lv.text
        cl = c.post("/api/claim", json={"code": lv.json()["code"], "device": device})
        assert cl.status_code == 200, cl.text
        app_token = cl.json()["token"]
        info = ctx.tokens.check(app_token, T.APP)
        pid = info.person

        # 人のフォルダーに観察を一つ（受け口は写真を解く別のサービスが要るので、ここでは直に置く）
        folder = R.Folder(ctx.people.folder(pid))
        folder.observations.mkdir(parents=True, exist_ok=True)
        obs = R.Observation(date="2026-11-28", time="09:00:00", language="ja")
        obs.write(folder.observations / obs.filename)

        # 窓が閉じている間は、パスキーを通ってもコードの手前の印が出ない
        cid = register(c)
        verifier, challenge = pkce()
        rid = rid_of(authorize(c, cid, challenge))
        b = c.post("/authorize/begin", json={"r": rid})
        f = c.post(
            "/authorize/finish",
            json={"r": rid, "state": b.json()["state"], "credential": key.login(b.json()["options"])},
        )
        assert f.status_code == 403 and f.json()["error"] == "window_closed"

        # アプリが「Claude と繋ぐ」の窓を開ける
        w = c.post("/api/connect-window", headers={"authorization": f"Bearer {app_token}"})
        assert w.status_code == 200, w.text
        assert ctx.windows.is_open(pid)

        # パスキー → 本人が「読む・書く」を押す → コード
        b = c.post("/authorize/begin", json={"r": rid})
        assert b.status_code == 200, b.text
        f = c.post(
            "/authorize/finish",
            json={"r": rid, "state": b.json()["state"], "credential": key.login(b.json()["options"])},
        )
        assert f.status_code == 200, f.text
        a = c.post("/authorize/approve", json={"r": rid, "grant": f.json()["grant"], "scope": "read write"})
        assert a.status_code == 200, a.text
        assert not ctx.windows.is_open(pid)

        # token（connector）と作り直し
        t = token(c, cid, code_of(a.json()["redirect"]), verifier)
        assert t.status_code == 200, t.text
        access = t.json()["access_token"]
        assert ctx.tokens.check(access, T.CONNECTOR).person == pid
        assert rpc(c, app_token, "tools/list").status_code == 401  # アプリの token は /mcp に入れない

        # /mcp の道具
        assert "2026-11-28-090000" in text_of(call_tool(c, access, "fields"))
        said = call_tool(c, access, "say", {"text": "今日は草を刈った"})
        assert said["isError"] is False, said
        wrote = call_tool(
            c,
            access,
            "write_reading",
            {"lines": [{"key": "overall", "text": "草が伸びている", "confidence": 0.7}], "model": "claude"},
        )
        assert wrote["isError"] is False, wrote
        back = R.Observation.read(folder.observations / obs.filename)
        assert back.model == "connector:claude"
        assert any("今日は草を刈った" in l.text for l in back.record)

        rf = refresh(c, cid, t.json()["refresh_token"])
        assert rf.status_code == 200, rf.text
        assert call_tool(c, rf.json()["access_token"], "read")["isError"] is False
