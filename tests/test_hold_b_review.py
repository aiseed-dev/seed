"""検査の指摘の直し（B の受け持ち）。検-090・104（note の印）、検-105（人を消す時）、
検-107 の 7・098 の 7（許した人を全部覚える）、検-107 の 1・098 の 6（客の命と上限）、098 の 13（link を辿らない）。
"""

from __future__ import annotations

import json

import pytest
from test_hold_b_kit import (
    authorize,
    call_tool,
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
    text_of,
    token,
)
from test_hold_b_mcp import seed_records

from seed import land
from seed import records as R
from seed.hold import mcp as HM
from seed.hold import oauth as HO


@pytest.fixture
def hold(tmp_path):
    ctx = make_ctx(tmp_path)
    with client(make_app(ctx)) as c:
        yield ctx, c


def _approve(c, ctx, pid, key, cid, scope="read write") -> dict:
    """在る客 cid で、その人が許して token まで。"""
    ctx.windows.open(pid)
    verifier, challenge = pkce()
    rid = rid_of(authorize(c, cid, challenge))
    f = passkey_step(c, rid, key)
    assert f.status_code == 200, f.text
    a = c.post("/authorize/approve", json={"r": rid, "grant": f.json()["grant"], "scope": scope})
    assert a.status_code == 200, a.text
    t = token(c, cid, code_of(a.json()["redirect"]), verifier)
    assert t.status_code == 200, t.text
    return t.json()


# ---------------------------------------------------------------- 1 note の印（検-090、104）


def test_note_lines_carry_outside_ai_mark(hold):
    ctx, c = hold
    pid, key = new_person(ctx)
    seed_records(ctx.people.folder(pid), "言葉")
    access = connect(c, ctx, pid, key)["access"]
    rec = call_tool(c, access, "note", {"text": "昔は田んぼ"})
    data = call_tool(c, access, "note", {"text": "地質は砂", "source": "地質図 p.3"})
    assert rec["isError"] is False and data["isError"] is False
    folder = R.Folder(ctx.people.folder(pid))
    r = next(l for l in folder.place_record() if "昔は田んぼ" in l.text)
    d = next(l for l in folder.place_data() if "地質は砂" in l.text)
    for line in (r, d):
        assert "書き取り: Claude の connector" in line.text
        assert "（本人、" not in line.text
    m = land.DATA_SRC_RE.match(d.text)  # 出典の形は今のまま読める
    assert m and m["src"] == "地質図 p.3"


# ---------------------------------------------------------------- 2 人を消す時（検-105）


def test_forget_person_removes_the_person_everywhere(hold):
    ctx, c = hold
    a, ka = new_person(ctx, "えー")
    b, kb = new_person(ctx, "びー")
    connect(c, ctx, a, ka)
    gb = connect(c, ctx, b, kb)
    provider = c.app.state.hold_oauth
    # a の待ちとコードもメモリに作る
    ctx.windows.open(a)
    cid = register(c)
    _, challenge = pkce()
    rid = rid_of(authorize(c, cid, challenge))
    assert passkey_step(c, rid, ka).status_code == 200
    rid2 = rid_of(authorize(c, cid, challenge))
    f2 = passkey_step(c, rid2, ka)
    ctx.windows.open(a)
    c.post("/authorize/approve", json={"r": rid2, "grant": f2.json()["grant"], "scope": "read"})
    path = ctx.settings.root / HO.CLIENTS_FILE
    assert a in path.read_text()
    assert any(code.subject == a for code in provider._codes.values())
    n = provider.forget_person(a)
    assert n >= 3
    assert a not in path.read_text()
    assert not any(x.person == a for x in provider.asks._asks.values())
    assert not any(code.subject == a for code in provider._codes.values())
    assert b in path.read_text()
    assert refresh(c, gb["client_id"], gb["refresh"]).status_code == 200  # b は止まらない
    assert provider.forget_person(a) == 0


# ---------------------------------------------------------------- 3 許した人を全部覚える（検-107 の 7、098 の 7）


def test_one_persons_end_does_not_stop_others_on_the_same_client(hold, monkeypatch):
    ctx, c = hold
    a, ka = new_person(ctx, "えー")
    b, kb = new_person(ctx, "びー")
    cid = register(c)
    ta = _approve(c, ctx, a, ka, cid)
    tb = _approve(c, ctx, b, kb, cid)
    rows = json.loads((ctx.settings.root / HO.CLIENTS_FILE).read_text())["clients"]
    assert set(rows[cid]["persons"]) == {a, b}
    # a の繋ぎを終える（取り消し）。許してから PENDING_LIFE 秒の後に、台帳の掃除が回る
    for x in ctx.tokens.connectors(a):
        ctx.tokens.revoke_family(x["family"], person=a)
    provider = c.app.state.hold_oauth
    now = provider.clock()
    later = lambda: now + HO.PENDING_LIFE + 1
    monkeypatch.setattr(provider, "clock", later)
    monkeypatch.setattr(provider.clients, "clock", later)
    register(c)  # 掃除が回る
    assert provider.clients.get(cid) is not None
    rf = refresh(c, cid, tb["refresh_token"])
    assert rf.status_code == 200, rf.text
    assert refresh(c, cid, ta["refresh_token"]).status_code == 400
    # b も終われば、客は外れる
    for x in ctx.tokens.connectors(b):
        ctx.tokens.revoke_family(x["family"], person=b)
    register(c)
    assert provider.clients.get(cid) is None


# ---------------------------------------------------------------- 4 客の命と上限（検-107 の 1、098 の 6）


def test_pending_client_life_and_cap_values():
    assert HO.PENDING_LIFE == 300
    assert HO.PENDING_MAX == 1000
    assert HO.REQUEST_LIFE <= HO.PENDING_LIFE


def test_pending_client_gone_after_five_minutes(hold, monkeypatch):
    _ctx, c = hold
    cid = register(c)
    provider = c.app.state.hold_oauth
    now = provider.clients.clock()
    monkeypatch.setattr(provider.clients, "clock", lambda: now + 299)
    assert provider.clients.get(cid) is not None
    monkeypatch.setattr(provider.clients, "clock", lambda: now + 301)
    assert provider.clients.get(cid) is None


def test_cap_full_does_not_stop_connected_people(hold, monkeypatch):
    ctx, c = hold
    pid, key = new_person(ctx)
    got = connect(c, ctx, pid, key)
    monkeypatch.setattr(HO, "PENDING_MAX", 2)
    register(c)
    register(c)
    r = c.post("/register", json={"redirect_uris": [HO.CALLBACK], "token_endpoint_auth_method": "none"})
    assert r.status_code == 400
    rf = refresh(c, got["client_id"], got["refresh"])
    assert rf.status_code == 200
    assert rpc(c, rf.json()["access_token"], "tools/list").status_code == 200


# ---------------------------------------------------------------- 5 link を辿らない（098 の 13）


@pytest.fixture
def linked(tmp_path):
    ctx = make_ctx(tmp_path)
    with client(make_app(ctx)) as c:
        pid, key = new_person(ctx)
        root = ctx.people.folder(pid)
        name = seed_records(root, "言葉")
        outside = tmp_path / "outside"
        outside.mkdir()
        secret = outside / "secret.md"
        secret.write_text("## Data\n- note: よその秘密\n\n## Record\n", "utf-8")
        access = connect(c, ctx, pid, key)["access"]
        yield ctx, c, root, secret, access, name


def test_land_does_not_follow_place_link(linked):
    _ctx, c, root, secret, access, _ = linked
    (root / "place.md").unlink()
    (root / "place.md").symlink_to(secret)
    got = call_tool(c, access, "land")
    assert got["isError"] is True
    assert "よその秘密" not in json.dumps(got, ensure_ascii=False)
    assert str(secret) not in text_of(got)


def test_note_does_not_write_through_place_link(linked):
    _ctx, c, root, secret, access, _ = linked
    (root / "place.md").unlink()
    (root / "place.md").symlink_to(secret)
    before = secret.read_bytes()
    got = call_tool(c, access, "note", {"text": "書く"})
    assert got["isError"] is True
    assert secret.read_bytes() == before


def test_observation_links_are_not_read(linked, tmp_path):
    _ctx, c, root, _secret, access, _name = linked
    other = tmp_path / "outside" / "2026-11-27-080000.md"
    obs = R.Observation(date="2026-11-27", time="08:00:00", language="ja")
    obs.record = [R.Line("said", "よその観察")]
    obs.write(other)
    (root / "observations" / other.name).symlink_to(other)
    outs = [
        call_tool(c, access, "read", {"observation": "2026-11-27-080000"}),
        call_tool(c, access, "timeline"),
        call_tool(c, access, "fields"),
        call_tool(c, access, "say", {"text": "x", "observation": "2026-11-27-080000"}),
    ]
    joined = json.dumps(outs, ensure_ascii=False)
    assert "よその観察" not in joined
    assert "2026-11-27-080000" not in text_of(outs[2])
    assert outs[0]["isError"] and outs[3]["isError"]
    assert [l.text for l in R.Observation.read(other).record] == ["よその観察"]  # 外のファイルに書いていない


def test_observations_dir_link_is_not_read(linked, tmp_path):
    _ctx, c, root, _secret, access, _name = linked
    real = root / "observations"
    moved = tmp_path / "outside" / "obs"
    real.rename(moved)
    real.symlink_to(moved)
    assert "(no observations yet)" in text_of(call_tool(c, access, "timeline"))
    assert call_tool(c, access, "read")["isError"] is True


def test_small_copy_link_is_not_read(linked, tmp_path):
    _ctx, c, root, _secret, access, _name = linked
    small = HM.small_copy(R.Folder(root), "photos/2026-11-28/IMG_0012.heic")
    target = tmp_path / "outside" / "x.jpg"
    target.write_bytes(small.read_bytes())
    small.unlink()
    small.symlink_to(target)
    got = call_tool(c, access, "photo", {"path": "photos/2026-11-28/IMG_0012.heic"})
    assert got["isError"] is True
