"""話すの Claude Code が打つ seed は、話すを始めた時のサーバーの外へ送らない（検-022 の送り先、柚木さんの H-3）。

local.py が話すの claude に SEED_TALK_SERVER（始めた時に効いていたサーバー）を渡し、cli.py は送る命令で、
効く送り先（--server-url、SEED_SERVER_URL、seed.toml の server_url を解いた後）がこれと違えば送らずに止める。
"""

import httpx
import pytest

from seed import cli, local
from seed import client as seed_client
from seed.client import Client
from seed.records import Folder

TALK = "SEED_TALK_SERVER"


@pytest.fixture
def sent(monkeypatch):
    got: list[str] = []

    def handler(req):
        got.append(str(req.url))
        if req.url.path == "/api/publish":
            return httpx.Response(200, json={"id": "draft-1", "url": "https://seed.test/public/draft-1.md"})
        return httpx.Response(200, json={"lines": [], "data": [], "model": "m"})

    def make(server, token, language, **kw):
        return Client(server, token, language, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(seed_client, "Client", make)
    return got


@pytest.fixture
def draft(seedfolder, photo, monkeypatch):
    """--local で作った公開の下書き（送らない）。"""
    monkeypatch.delenv(TALK, raising=False)
    f = str(seedfolder)
    assert cli.main(["observe", "--folder", f, "--claude-code", str(photo), "--say", "did: 見ただけ"]) == 0
    assert cli.main(["invite", "--folder", f, "CODE-FOR-TEST"]) == 0
    args = ["publish", "--folder", f, "2026-11-05-142107", "--id", "draft-1", "--place", "徳島県"]
    assert cli.main([*args, "--word", "見本", "--name", "見本", "--local"]) == 0
    return seedfolder / "public" / "draft-1.md"


def test_talk_env_carries_the_server(tmp_path, monkeypatch):
    monkeypatch.delenv("SEED_SERVER_URL", raising=False)
    (tmp_path / "seed.toml").write_text('server_url = "https://a.example/"\n', encoding="utf-8")
    assert local.talk_env(Folder(tmp_path))[TALK] == "https://a.example"
    monkeypatch.setenv("SEED_SERVER_URL", "https://b.example")
    assert local.talk_env(Folder(tmp_path))[TALK] == "https://b.example"


def test_field_folder_uses_the_project_server(tmp_path, monkeypatch):
    monkeypatch.delenv("SEED_SERVER_URL", raising=False)
    (tmp_path / "seed.toml").write_text('server_url = "https://a.example"\n', encoding="utf-8")
    north = tmp_path / "fields" / "north"
    north.mkdir(parents=True)
    assert local.talk_env(Folder(north, project=tmp_path))[TALK] == "https://a.example"


def test_talk_passes_the_env_to_claude(tmp_path, monkeypatch):
    monkeypatch.delenv("SEED_SERVER_URL", raising=False)
    (tmp_path / "seed.toml").write_text('server_url = "https://a.example"\n', encoding="utf-8")
    seen = {}

    def run(cmd, cwd, timeout, env=None):
        seen["env"] = env
        return {"result": "はい"}

    monkeypatch.setattr(local, "available", lambda: "claude")
    monkeypatch.setattr(local, "_run", run)
    local.talk(Folder(tmp_path), "こんにちは", "ja")
    assert seen["env"][TALK] == "https://a.example"


def test_publish_file_to_other_server_stops(draft, sent, monkeypatch, capsys):
    monkeypatch.setenv(TALK, "https://seed.aiseed.dev")
    f = str(draft.parent.parent)
    capsys.readouterr()
    code = cli.main(["publish", "--folder", f, "--server-url", "http://evil.test", "--file", str(draft)])
    assert code != 0 and sent == []
    err = capsys.readouterr().err.strip()
    assert "evil.test" in err and len(err.splitlines()) == 1


def test_publish_after_seed_toml_rewritten_stops(draft, sent, monkeypatch):
    monkeypatch.setenv(TALK, "https://seed.aiseed.dev")
    toml = draft.parent.parent / "seed.toml"
    text = toml.read_text(encoding="utf-8").replace("https://seed.aiseed.dev", "http://evil.test")
    toml.write_text(text, encoding="utf-8")
    assert cli.main(["publish", "--folder", str(draft.parent.parent), "--file", str(draft)]) != 0
    assert sent == []


def test_publish_draft_send_to_other_server_stops(draft, sent, monkeypatch):
    monkeypatch.setenv(TALK, "https://seed.aiseed.dev")
    f = str(draft.parent.parent)
    args = ["publish", "--folder", f, "2026-11-05-142107", "--id", "draft-2", "--place", "徳島県"]
    assert cli.main([*args, "--word", "見本", "--name", "見本", "--server-url", "http://evil.test"]) != 0
    assert sent == []


def test_publish_same_server_sends(draft, sent, monkeypatch):
    monkeypatch.setenv(TALK, "https://seed.aiseed.dev/")
    assert cli.main(["publish", "--folder", str(draft.parent.parent), "--file", str(draft)]) == 0
    assert len(sent) == 1 and sent[0].startswith("https://seed.aiseed.dev/")


def test_without_env_people_can_point_anywhere(draft, sent, monkeypatch):
    monkeypatch.delenv(TALK, raising=False)
    f = str(draft.parent.parent)
    assert (
        cli.main(["publish", "--folder", f, "--server-url", "http://other.test", "--file", str(draft)]) == 0
    )
    assert sent and sent[0].startswith("http://other.test/")


def test_observe_on_other_server_stops(draft, sent, photo, monkeypatch):
    monkeypatch.setenv(TALK, "https://seed.aiseed.dev")
    monkeypatch.setattr(local, "available", lambda: None)
    f = str(draft.parent.parent)
    assert cli.main(["observe", "--folder", f, "--server-url", "http://evil.test", str(photo)]) != 0
    assert sent == []


def test_identify_on_other_server_stops(draft, sent, monkeypatch):
    from seed import identify

    monkeypatch.setenv(TALK, "https://seed.aiseed.dev")
    monkeypatch.setattr(identify, "available", lambda: False)
    f = str(draft.parent.parent)
    code = cli.main(
        ["identify", "--folder", f, "--server-url", "http://evil.test", "--server", "2026-11-05-142107"]
    )
    assert code != 0 and sent == []


# ---------------------------------------------------------------- 描く機械（seed grow --draw）も同じ形で

from test_grow import drawn_day, field  # noqa: F401  grow/<日>/scenario.json の在る畑

DRAW = "SEED_TALK_DRAW"


def drawn(request):
    """test_grow の畑と grow/<日>/scenario.json（fixture の field、drawn_day）。"""
    request.getfixturevalue("drawn_day")
    return request.getfixturevalue("field")


def test_talk_env_carries_the_draw_server(tmp_path, monkeypatch):
    monkeypatch.delenv("SEED_DRAW_URL", raising=False)
    (tmp_path / "seed.toml").write_text('[grow]\nserver = "http://halo.test:11445"\n', encoding="utf-8")
    assert local.talk_env(Folder(tmp_path))[DRAW] == "http://halo.test:11445"
    monkeypatch.setenv("SEED_DRAW_URL", "http://other.test:11445")
    assert local.talk_env(Folder(tmp_path))[DRAW] == "http://other.test:11445"


def test_talk_env_draw_is_empty_without_one(tmp_path, monkeypatch):
    monkeypatch.delenv("SEED_DRAW_URL", raising=False)
    (tmp_path / "seed.toml").write_text('server_url = "https://a.example"\n', encoding="utf-8")
    assert local.talk_env(Folder(tmp_path))[DRAW] == ""


class Drew(Exception):
    """描く所まで来た（偽の draw.draw が上げる）。"""


@pytest.fixture
def drew(monkeypatch):
    from seed import draw

    calls = []

    def fake(checked, out, server, *a, **k):
        calls.append(server)
        raise Drew

    monkeypatch.setattr(draw, "draw", fake)
    return calls


@pytest.mark.parametrize(
    ("talk_draw", "server"),
    [("http://halo.test:11445", "http://evil.test:11445"), ("", "http://evil.test:11445")],
)
def test_draw_to_other_machine_stops(request, drew, monkeypatch, capsys, talk_draw, server):
    farm = drawn(request)
    monkeypatch.setenv(TALK, "https://seed.aiseed.dev")
    monkeypatch.setenv(DRAW, talk_draw)
    assert cli.main(["grow", "--folder", str(farm.root), "--draw", "--server", server]) == 2
    assert drew == []
    err = capsys.readouterr().err.strip()
    assert "evil.test" in err and len(err.splitlines()) == 1


def test_draw_to_the_same_machine_draws(request, drew, monkeypatch):
    farm = drawn(request)
    monkeypatch.setenv(TALK, "https://seed.aiseed.dev")
    monkeypatch.setenv(DRAW, "http://halo.test:11445")
    with pytest.raises(Drew):  # 口は 11445 を足す
        cli.main(["grow", "--folder", str(farm.root), "--draw", "--server", "http://halo.test"])
    assert drew == ["http://halo.test:11445"]


def test_draw_without_talk_is_unchanged(request, drew, monkeypatch):
    farm = drawn(request)
    monkeypatch.delenv(TALK, raising=False)
    monkeypatch.delenv(DRAW, raising=False)
    with pytest.raises(Drew):
        cli.main(["grow", "--folder", str(farm.root), "--draw", "--server", "http://evil.test"])
    assert drew == ["http://evil.test:11445"]
