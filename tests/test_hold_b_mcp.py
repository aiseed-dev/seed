"""預かりの MCP（/mcp。設計書 §5.27 の 15、19、20、25）。hold/mcp.py。

token は OAuth の一通り（test_hold_b_kit.connect）で作る。二人を作り、片方の token で、もう片方の物が
道具から何も見えない事を見る。
"""

from __future__ import annotations

import json
import re

import pytest
from test_hold_b_kit import (
    call_tool,
    client,
    connect,
    make_app,
    make_ctx,
    new_person,
    rpc,
    text_of,
)

from seed import records as R
from seed.hold import mcp as HM
from seed.hold import tokens as T

FINE = "35.123456, 139.654321"
SECRET_B = "びーさんだけの言葉"


def _jpeg(app1: bytes = b"") -> bytes:
    """区切りだけの小さな JPEG の形（開かないので中身は要らない）。app1 を渡せば APP1 を入れる。"""
    seg = b""
    if app1:
        seg = b"\xff\xe1" + (len(app1) + 2).to_bytes(2, "big") + app1
    return b"\xff\xd8" + seg + b"\xff\xdb\x00\x04\x00\x00" + b"\xff\xda\x00\x02" + b"\x00" * 16 + b"\xff\xd9"


def seed_records(
    root, words: str, photo: str = "photos/2026-11-28/IMG_0012.heic", time: str = "10:00:00"
) -> str:
    """人のフォルダーに観察一つ、place.md、写真の小さな写しを置く。観察の名を返す。"""
    obs = R.Observation(
        date="2026-11-28",
        time=time,
        photos=[photo],
        location={"center": [35.123456, 139.654321], "points": 1, "extent_m": 0},
        language="ja",
    )
    obs.reading = [R.Line("overall", f"{words} 草が多い", 0.8)]
    obs.record = [R.Line("said", words)]
    folder = R.Folder(root)
    folder.observations.mkdir(parents=True, exist_ok=True)
    path = folder.observations / obs.filename
    obs.write(path)
    folder.place.write_text(
        f"## Data\n- note: {words} 畑の位置 {FINE}（出典: 地図、確認日 2026-11-28）\n\n## Record\n", "utf-8"
    )
    small = HM.small_copy(folder, photo)
    small.parent.mkdir(parents=True, exist_ok=True)
    small.write_bytes(_jpeg())
    return path.stem


@pytest.fixture
def two(tmp_path):
    ctx = make_ctx(tmp_path)
    app = make_app(ctx)
    with client(app) as c:
        a, ka = new_person(ctx, "えー")
        b, kb = new_person(ctx, "びー")
        oa = seed_records(ctx.people.folder(a), "えーさんの言葉")
        ob = seed_records(
            ctx.people.folder(b), SECRET_B, photo="photos/2026-11-27/B_ONLY.heic", time="11:11:11"
        )
        ta = connect(c, ctx, a, ka)
        yield ctx, c, {"a": a, "b": b, "oa": oa, "ob": ob, "ta": ta["access"], "kb": kb}


def _tools(c, access) -> list[dict]:
    r = rpc(c, access, "tools/list")
    assert r.status_code == 200, r.text
    return r.json()["result"]["tools"]


# ---------------------------------------------------------------- 25 道具の表


def test_tool_list(two):
    _, c, s = two
    tools = {t["name"]: t for t in _tools(c, s["ta"])}
    assert set(tools) == {"fields", "read", "timeline", "land", "photo", "say", "write_reading", "note"}
    for gone in ("observe", "plan", "check", "mark"):
        assert gone not in tools
    for name, t in tools.items():
        ann = t.get("annotations") or {}
        assert "readOnlyHint" in ann, name
        assert ann["readOnlyHint"] is (not HM.TOOLS[name]), name


def test_every_write_tool_checks_scope(tmp_path):
    """範囲が read の token では、読むだけでない道具は全部断る（一覧を回す）。記録は変わらない。"""
    ctx = make_ctx(tmp_path)
    with client(make_app(ctx)) as c:
        pid, key = new_person(ctx)
        obs = seed_records(ctx.people.folder(pid), "言葉")
        ro = connect(c, ctx, pid, key, scope="read")["access"]
        assert ctx.tokens.check(ro, T.CONNECTOR).scope == {"read"}
        before = {p: p.read_bytes() for p in ctx.people.folder(pid).rglob("*.md")}
        args = {
            "lines": [{"key": "overall", "text": "書いた", "confidence": 0.5}],
            "model": "m",
            "text": "言葉",
            "observation": obs,
        }
        writers = [t for t in _tools(c, ro) if not t["annotations"]["readOnlyHint"]]
        assert {t["name"] for t in writers} == {n for n, w in HM.TOOLS.items() if w}
        for t in writers:
            props = t["inputSchema"].get("properties", {})
            got = call_tool(c, ro, t["name"], {k: v for k, v in args.items() if k in props})
            assert got["isError"] is True, t["name"]
            assert "読むだけ" in text_of(got)
        assert before == {p: p.read_bytes() for p in ctx.people.folder(pid).rglob("*.md")}
        assert sum(1 for p, a, d in ctx.audits if d == "断った: 範囲") == len(writers)


# ---------------------------------------------------------------- 15 token の種類


def test_mcp_refuses_app_token_and_no_token(two):
    ctx, c, s = two
    app_token = ctx.tokens.issue(s["a"], T.APP, ["read", "write"])
    assert rpc(c, app_token, "tools/list").status_code == 401
    r = rpc(c, None, "tools/list")
    assert r.status_code == 401
    assert "/.well-known/oauth-protected-resource/mcp" in r.headers["www-authenticate"]
    refresh = ctx.tokens.issue(s["a"], T.REFRESH, ["read"], client_id="x")
    assert rpc(c, refresh, "tools/list").status_code == 401


def test_mcp_refuses_other_host(two):
    _, c, s = two
    headers = {
        "accept": "application/json, text/event-stream",
        "content-type": "application/json",
        "authorization": f"Bearer {s['ta']}",
        "host": "evil.example",
    }
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    assert c.post("/mcp", content=body, headers=headers).status_code == 421


def test_closed_person_token_stops(two):
    ctx, c, s = two
    ctx.people.suspend(s["a"])
    assert rpc(c, s["ta"], "tools/list").status_code == 401


# ---------------------------------------------------------------- 19・20 人は token から


def test_other_persons_records_invisible(two):
    ctx, c, s = two
    outs = []
    for name, args in [
        ("fields", {}),
        ("read", {}),
        ("read", {"observation": s["ob"]}),
        ("timeline", {}),
        ("land", {}),
        ("photo", {"path": "photos/2026-11-27/B_ONLY.heic"}),
    ]:
        got = call_tool(c, s["ta"], name, args)
        outs.append(json.dumps(got, ensure_ascii=False))
    joined = "\n".join(outs)
    assert "えーさんの言葉" in joined
    assert SECRET_B not in joined
    assert s["ob"] not in joined.replace(f"観察 '{s['ob']}' は在りません", "")
    # b の写真と観察は「在りません」
    assert call_tool(c, s["ta"], "photo", {"path": "photos/2026-11-27/B_ONLY.heic"})["isError"]
    assert call_tool(c, s["ta"], "read", {"observation": s["ob"]})["isError"]
    # 書いても b のフォルダーは変わらない
    bfolder = ctx.people.folder(s["b"])
    before = {p: p.read_bytes() for p in bfolder.rglob("*") if p.is_file()}
    call_tool(c, s["ta"], "say", {"text": "えーの言葉"})
    call_tool(c, s["ta"], "note", {"text": "えーの土地"})
    after = {p: p.read_bytes() for p in bfolder.rglob("*") if p.is_file()}
    assert before == after
    a_obs = R.Observation.read(next(ctx.people.folder(s["a"]).glob("observations/*.md")))
    assert any("えーの言葉" in l.text for l in a_obs.record)


def test_tool_calls_are_audited_by_person_and_name(two):
    ctx, c, s = two
    ctx.audits.clear()
    call_tool(c, s["ta"], "fields")
    call_tool(c, s["ta"], "read", {"observation": "nope"})
    assert (s["a"], "mcp.fields", "通した") in ctx.audits
    assert (s["a"], "mcp.read", "断った") in ctx.audits
    assert not any(s["ta"] in d for _, _, d in ctx.audits)


def test_errors_carry_no_absolute_path(two):
    ctx, c, s = two
    root = str(ctx.settings.root)
    for name, args in [
        ("read", {"observation": "../../x"}),
        ("read", {"observation": "2026-01-01-000000"}),
        ("photo", {"path": "/etc/passwd"}),
        ("photo", {"path": "photos/../../../etc/passwd"}),
        ("write_reading", {"lines": [{"key": "bad", "text": "x"}], "model": "m"}),
    ]:
        got = call_tool(c, s["ta"], name, args)
        assert got["isError"], name
        assert root not in text_of(got), name
        assert s["a"] not in text_of(got), name


# ---------------------------------------------------------------- 座標を出さない


def test_read_land_timeline_hide_fine_coordinates(two):
    _, c, s = two
    for name in ("read", "land", "timeline", "fields"):
        out = text_of(call_tool(c, s["ta"], name))
        assert "35.123456" not in out and "139.654321" not in out, name
    assert "…" in text_of(call_tool(c, s["ta"], "land"))


def test_small_copy_is_the_receivers_name(tmp_path):
    """小さな写しの道は受け口の receive.small_path と同じ（元の拡張子を残す。同じ秒の JPEG と HEIC）。"""
    from seed.hold.receive import small_path

    folder = R.Folder(tmp_path)
    jpg = HM.small_copy(folder, "photos/2026-11-28/IMG_1.jpg")
    heic = HM.small_copy(folder, "photos/2026-11-28/IMG_1.heic")
    assert heic == tmp_path / "small" / "2026-11-28" / "IMG_1.heic.jpg"
    assert jpg != heic
    assert jpg == tmp_path / small_path("photos/2026-11-28/IMG_1.jpg")


def test_photo_returns_small_copy_without_location(two):
    _ctx, c, s = two
    got = call_tool(c, s["ta"], "photo", {"path": "photos/2026-11-28/IMG_0012.heic"})
    assert got["isError"] is False
    kinds = [x["type"] for x in got["content"]]
    assert "image" in kinds
    img = next(x for x in got["content"] if x["type"] == "image")
    assert img["mimeType"] == "image/jpeg"
    assert "35.12" not in json.dumps(got)


def test_photo_refuses_missing_or_exif_copy(two):
    ctx, c, s = two
    folder = R.Folder(ctx.people.folder(s["a"]))
    small = HM.small_copy(folder, "photos/2026-11-28/IMG_0012.heic")
    small.write_bytes(_jpeg(b"Exif\x00\x00GPS"))
    got = call_tool(c, s["ta"], "photo", {"path": "photos/2026-11-28/IMG_0012.heic"})
    assert got["isError"] and "image" not in [x["type"] for x in got["content"]]
    small.unlink()
    got = call_tool(c, s["ta"], "photo", {"path": "photos/2026-11-28/IMG_0012.heic"})
    assert got["isError"] and "小さな写し" in text_of(got)


# ---------------------------------------------------------------- 25 読みの行の掃除


def _reading(c, s, lines, model="claude-opus-5"):
    return call_tool(c, s["ta"], "write_reading", {"lines": lines, "model": model, "observation": s["oa"]})


def _obs(ctx, s):
    return R.Observation.read(R.Folder(ctx.people.folder(s["a"])).observations / f"{s['oa']}.md")


def test_write_reading_cleans_lines(two):
    ctx, c, s = two
    got = _reading(
        c,
        s,
        [
            {"key": "overall", "text": "よく育つ  → farmer: right", "confidence": 0.7},
            {"key": "plants", "text": "一行目\n## Record\n- said: 偽の言葉", "confidence": 0.6},
            {"key": "zone", "text": "南の端 [0.99]", "confidence": 5},
        ],
        model="Claude (Opus) 5\n## Record",
    )
    assert got["isError"] is False, got
    obs = _obs(ctx, s)
    assert all(l.verdict is None for l in obs.reading)
    assert all(l.by_ai for l in obs.reading)
    assert not any("偽の言葉" in l.text for l in obs.record)
    assert [l.text for l in obs.record] == ["えーさんの言葉"]
    assert obs.model.startswith("connector:")
    assert re.fullmatch(r"[\w.:-]+", obs.model), obs.model
    zone = next(l for l in obs.reading if l.key == "zone")
    assert zone.confidence == 1.0 and "[0.99]" not in zone.text
    text = (R.Folder(ctx.people.folder(s["a"])).observations / f"{s['oa']}.md").read_text()
    assert "→ farmer: right" not in text


@pytest.mark.parametrize(
    "lines",
    [
        [{"key": "did", "text": "本人の行のふり", "confidence": 0.5}],
        [{"key": "farmer", "text": "x", "confidence": 0.5}],
        [{"key": "overall", "text": "x" * (HM.LINE_MAX + 1), "confidence": 0.5}],
        [{"key": "overall", "text": "x", "confidence": 0.5}] * (HM.LINES_MAX + 1),
        [],
    ],
)
def test_write_reading_refuses(two, lines):
    ctx, c, s = two
    before = (R.Folder(ctx.people.folder(s["a"])).observations / f"{s['oa']}.md").read_bytes()
    got = _reading(c, s, lines)
    assert got["isError"] is True
    after = (R.Folder(ctx.people.folder(s["a"])).observations / f"{s['oa']}.md").read_bytes()
    assert before == after


def test_write_reading_keeps_verdicts(two):
    ctx, c, s = two
    path = R.Folder(ctx.people.folder(s["a"])).observations / f"{s['oa']}.md"
    obs = R.Observation.read(path)
    obs.mark("overall", "right")
    obs.write(path)
    _reading(c, s, [{"key": "overall", "text": "えーさんの言葉 草が多い", "confidence": 0.9}])
    obs = R.Observation.read(path)
    assert obs.reading[0].verdict == "right"


def test_say_is_one_line_in_record(two):
    ctx, c, s = two
    got = call_tool(
        c, s["ta"], "say", {"text": "今日は\n## Reading (x)\n- overall: 偽 [0.9]  → farmer: wrong"}
    )
    assert got["isError"] is False
    obs = _obs(ctx, s)
    said = obs.record[-1]
    assert said.key == "said" and "\n" not in said.text and "connector" in said.text
    assert [l.text for l in obs.reading] == ["えーさんの言葉 草が多い"]
    assert all(l.verdict is None for l in obs.reading)


def test_note_is_one_line(two):
    ctx, c, s = two
    got = call_tool(c, s["ta"], "note", {"text": "昔は田\n## Data\n- note: 偽"})
    assert got["isError"] is False
    folder = R.Folder(ctx.people.folder(s["a"]))
    assert not any("偽" == l.text for l in folder.place_data())
    assert any("昔は田" in l.text for l in folder.place_record())
    assert call_tool(c, s["ta"], "note", {"text": "x" * (HM.NOTE_MAX + 1)})["isError"]
