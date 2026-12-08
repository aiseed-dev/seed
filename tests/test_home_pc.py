# SPDX-License-Identifier: AGPL-3.0-or-later
"""家の PC の繋ぎを外のサーバーと分ける、スマートフォンでも畑を分けて見る（設計書 §5.34）。

12-08 に PC のアプリの歯車の「PC を探す」で、PC の server_url が自分の 8800 番に替わり、外のサーバーの招待コードが
消えた。家の PC は home_url と home_invite に持ち、外のサーバー（server_url、invite）には触らない。
網には出ない（家のサーバーは TestClient、Client は MockTransport）。
"""

import asyncio
import json
import tomllib

import flet as ft
import httpx
import pytest
from test_app import App, FakePage, texts
from test_home import multi, server, single
from test_photos import make_jpeg

from seed import cli
from seed import client as seed_client
from seed import settings as settings_mod
from seed.app import cards, home_pc, talk
from seed.app import main as main_mod
from seed.records import Folder, Line

HOME = "http://192.0.2.5:8800"
OUTSIDE = "https://seed.example"


def run(coro):
    return asyncio.run(coro)


def phone(seedfolder, platform=ft.PagePlatform.ANDROID) -> App:
    page = FakePage()
    page.platform = platform
    app = App(page, str(seedfolder))
    app.lang = "ja"
    return app


def pc(seedfolder) -> App:
    app = App(FakePage(), str(seedfolder))
    app.lang = "ja"
    return app


# ---------------------------------------------------------------- 設定の欄


def test_home_url_and_home_invite_are_kept_apart(tmp_path, credentials_in_tmp, monkeypatch):
    monkeypatch.delenv("SEED_SERVER_URL", raising=False)
    st = settings_mod.load(tmp_path / "f")
    data = tomllib.loads((tmp_path / "f" / "seed.toml").read_text(encoding="utf-8"))
    assert "home_url" not in data  # 見つけるまでは書かない
    st.server_url, st.invite = OUTSIDE, "inv-outside-0001"
    st.set_home(HOME + "/")
    st.home_invite = "483271"
    st.save()
    data = tomllib.loads((tmp_path / "f" / "seed.toml").read_text(encoding="utf-8"))
    assert data["home_url"] == HOME and "home_invite" not in data and "483271" not in str(data)
    assert "483271" not in repr(st)  # 例外の文やログにも出ない
    cred = tomllib.loads(credentials_in_tmp.read_text(encoding="utf-8"))
    assert cred["home_invite"] == "483271" and cred["invite"] == "inv-outside-0001"
    again = settings_mod.load(tmp_path / "f")
    assert (again.home_url, again.home_invite) == (HOME, "483271")
    assert (again.server, again.invite) == (OUTSIDE, "inv-outside-0001")
    # 写真の読みと話すと動画は家の PC へ、その PC の招待コードで
    assert (again.reader, again.reader_invite) == (HOME, "483271")


def test_another_pc_drops_the_old_pc_code(tmp_path):
    st = settings_mod.load(tmp_path / "f")
    st.set_home(HOME)
    st.home_invite = "483271"
    st.set_home(HOME + "/")  # 同じ PC
    assert st.home_invite == "483271"
    st.set_home("http://192.0.2.9:8800")  # 別の PC へは前の PC の招待コードを送らない（検-093）
    assert st.home_invite == "" and st.reader_invite == ""


def test_server_for_this_run_wins_over_the_home_pc(tmp_path, monkeypatch):
    st = settings_mod.load(tmp_path / "f")
    st.set_home(HOME)
    st.home_invite = "483271"
    monkeypatch.setenv("SEED_SERVER_URL", "https://other.example")
    assert not st.to_home and st.reader == "https://other.example" and st.reader_invite != "483271"


def test_move_home_moves_the_pc_out_of_server_url(tmp_path, monkeypatch):
    monkeypatch.delenv("SEED_SERVER_URL", raising=False)
    st = settings_mod.load(tmp_path / "f")
    st.server_url = HOME
    st.invite = "483271"  # 古い形: 家の PC の 6 桁を外のサーバーの欄に
    settings_mod.move_home(st)
    assert (st.home_url, st.home_invite) == (HOME, "483271")
    assert st.server_url == settings_mod.DEFAULT_SERVER and st.invite == "" and st.invite_url == ""
    # PC のアプリでは移さず、外のサーバーの欄を戻すだけ
    st2 = settings_mod.load(tmp_path / "g")
    st2.server_url, st2.invite = HOME, "483271"
    settings_mod.move_home(st2, keep=False)
    assert st2.home_url == "" and st2.home_invite == "" and st2.server_url == settings_mod.DEFAULT_SERVER
    assert st2.invite == ""


def test_move_home_keeps_the_outside_code_bound_to_the_default(tmp_path, monkeypatch):
    """外のサーバーと組の招待コードは残す（server_url が戻れば、また送れる）。"""
    monkeypatch.delenv("SEED_SERVER_URL", raising=False)
    st = settings_mod.load(tmp_path / "f")
    st.invite = "inv-outside-0001"  # 既定のサーバーと組
    st.server_url = HOME
    assert st.invite == ""  # 組が違うので家の PC へは送らない
    settings_mod.move_home(st)
    assert st.home_url == HOME and st.home_invite == ""
    assert st.server == settings_mod.DEFAULT_SERVER and st.invite == "inv-outside-0001"


# ---------------------------------------------------------------- 開いた時に古い形を移す


def test_phone_moves_the_old_form_on_open(seedfolder, monkeypatch):
    monkeypatch.setattr(seed_client, "is_home", lambda url, *a, **k: url.rstrip("/") == HOME)
    app = phone(seedfolder)
    app.settings.server_url = HOME
    app.settings.invite = "483271"
    app.settings.save()
    assert run(home_pc.migrate(app)) is True
    saved = settings_mod.load(seedfolder)
    assert (saved.home_url, saved.home_invite) == (HOME, "483271")
    assert saved.server_url == settings_mod.DEFAULT_SERVER and saved.invite == ""
    assert run(home_pc.migrate(app)) is False  # 二度目は何もしない


def test_pc_puts_the_outside_server_back_on_open(seedfolder, monkeypatch):
    """12-08 の PC: server_url が自分の 8800 番。PC は家の PC へ送らないので、移さずに既定へ戻す。"""
    monkeypatch.setattr(seed_client, "is_home", lambda url, *a, **k: url.rstrip("/") == HOME)
    app = pc(seedfolder)
    app.settings.server_url = HOME
    app.settings.read = "server"
    app.settings.save()
    assert run(home_pc.migrate(app)) is True
    saved = settings_mod.load(seedfolder)
    assert saved.server_url == settings_mod.DEFAULT_SERVER and saved.home_url == ""
    assert saved.read == "server"  # 読む所は替えない


def test_no_network_leaves_it_for_the_next_open(seedfolder):
    app = phone(seedfolder)  # conftest: is_home は網に出ず False（届かない時と同じ）
    app.settings.server_url = HOME
    app.settings.invite = "483271"
    app.settings.save()
    assert run(home_pc.migrate(app)) is False
    saved = settings_mod.load(seedfolder)
    assert saved.server_url == HOME and saved.invite == "483271" and saved.home_url == ""


def test_open_runs_the_move_in_the_background(seedfolder, monkeypatch):
    asked = []
    monkeypatch.setattr(seed_client, "is_home", lambda url, *a, **k: asked.append(url) or False)
    app = phone(seedfolder)
    app.settings.server_url = HOME
    run(main_mod.home_start(app))
    assert asked == [HOME]


def test_moving_while_switching_ids_writes_nothing(seedfolder, monkeypatch):
    app = phone(seedfolder)
    st = app.settings
    st.server_url = HOME
    st.save()

    def switch(url, *a, **k):
        app.settings = settings_mod.load(seedfolder)  # 聞く間に開き直した
        return True

    monkeypatch.setattr(seed_client, "is_home", switch)
    assert run(home_pc.migrate(app)) is False
    assert settings_mod.load(seedfolder).server_url == HOME  # 次に開いた時に移す


# ---------------------------------------------------------------- 送り先


def test_reads_go_to_the_home_pc_with_its_code_and_others_go_outside(tmp_path, monkeypatch):
    """家の PC が決まっていれば、写真の読みはその PC へその PC の招待コードで。外のサーバーの招待コードは送らない。"""
    monkeypatch.delenv("SEED_SERVER_URL", raising=False)
    proj = multi(tmp_path)
    st = settings_mod.load(proj)
    st.server_url, st.invite = OUTSIDE, "inv-outside-0001"
    st.set_home(HOME)
    st.home_invite = "483271"
    folder = st.field_folder("a")
    cli.prepare(folder)
    src = make_jpeg(tmp_path / "in" / "big.jpg", size=(1200, 800))
    obs = cli.ingest(folder, [src], "text", "ja")
    seen = []

    def handler(req):
        seen.append((str(req.url), req.read()))
        return httpx.Response(200, json={"lines": [], "data": [], "model": "claude-code"})

    real = seed_client.Client
    monkeypatch.setattr(
        seed_client,
        "Client",
        lambda s, t, lg, **kw: real(
            s, t, lg, transport=httpx.MockTransport(handler), invite=kw.get("invite")
        ),
    )
    cli.read_on_server(st, folder, obs, [src])
    url, body = seen[0]
    assert url == HOME + "/api/read"
    assert b"483271" in body and b"inv-outside-0001" not in body
    assert src.read_bytes() in body  # 家の PC へは縮めない元
    assert b'name="field"' in body and b"\r\n\r\na\r\n" in body  # 選んだ畑の名


def test_app_clients_split_by_what_is_sent(seedfolder, monkeypatch):
    monkeypatch.delenv("SEED_SERVER_URL", raising=False)
    app = phone(seedfolder)
    app.settings.server_url, app.settings.invite = OUTSIDE, "inv-outside-0001"
    app.settings.set_home(HOME)
    app.settings.home_invite = "483271"
    with app.client(app.settings, reader=True) as c:  # 動画
        assert (c.base, c.invite) == (HOME, "483271")
    with app.client() as c:  # 公開、一言、照会
        assert (c.base, c.invite) == (OUTSIDE, "inv-outside-0001")
    assert talk.routes(app) == ["server"]
    assert run(talk.home_server(app)) is True


def test_home_pc_without_its_code_asks_for_the_six_digits(seedfolder, monkeypatch):
    """家の PC が決まって 6 桁がまだ無い時は、外のサーバーの招待コードが在っても、PC の 6 桁を頼む。"""
    monkeypatch.delenv("SEED_SERVER_URL", raising=False)
    app = phone(seedfolder)
    app.settings.invite = "inv-outside-0001"
    app.settings.set_home(HOME)
    assert talk.routes(app) == []
    obs = talk.Observation("2026-12-08", "10:00:00")
    assert run(talk.read_obs(app, obs)) is False
    assert app.state["await_invite"] and app.state["invite_digits"]
    assert app.state["talk"][-1]["text"] == app.t("home_code_ask", url=HOME)


# ---------------------------------------------------------------- 家のサーバーの畑の並び


def test_api_fields_lists_the_fields_with_the_code(tmp_path):
    proj = multi(tmp_path)
    c, code = server(tmp_path, proj)
    r = c.get("/api/fields", headers={"x-seed-invite": code})
    assert r.status_code == 200 and r.json() == {"fields": ["a", "b"], "current": "b"}


def test_api_fields_refuses_without_the_code(tmp_path):
    c, _ = server(tmp_path, multi(tmp_path))
    assert c.get("/api/fields").status_code == 403
    assert c.get("/api/fields", headers={"x-seed-invite": "000000x"}).status_code == 403


def test_api_fields_on_a_single_field_project(tmp_path):
    c, code = server(tmp_path, single(tmp_path))
    assert c.get("/api/fields", headers={"x-seed-invite": code}).json() == {"fields": [], "current": ""}


def test_api_fields_is_only_on_a_home_server(tmp_path):
    from fastapi.testclient import TestClient
    from test_server import INVITE

    from seed.server.main import create_app
    from seed.server.settings import Settings

    st = Settings(
        api_key=None,
        public_dir=tmp_path / "public",
        daily_usd=1.0,
        daily_reads=1,
        per_token_reads=1,
        per_ip_reads=1,
        model="m",
        skill_dir=tmp_path,
        invites={INVITE: "てすと"},
    )
    c = TestClient(create_app(st))
    assert c.get("/api/fields", headers={"x-seed-invite": INVITE}).status_code == 404


def test_client_fields_sends_the_code_in_a_header(monkeypatch):
    seen = {}

    def handler(req):
        seen.update(url=str(req.url), invite=req.headers.get("x-seed-invite"))
        return httpx.Response(200, json={"fields": ["a", 3, "b"], "current": None})

    c = seed_client.Client(HOME, "tok", "ja", transport=httpx.MockTransport(handler), invite="483271")
    assert c.fields() == {"fields": ["a", "b"], "current": ""}
    assert seen == {"url": HOME + "/api/fields", "invite": "483271"}


# ---------------------------------------------------------------- スマートフォンで畑を選ぶ


@pytest.fixture
def linked(seedfolder, monkeypatch):
    """家の PC と繋いだスマートフォン。PC の畑の並びの口を偽物に替える（box の答えを返す。None なら届かない）。"""
    monkeypatch.delenv("SEED_SERVER_URL", raising=False)
    app = phone(seedfolder)
    app.settings.set_home(HOME)
    app.settings.home_invite = "483271"
    app.settings.save()
    box = {"answer": {"fields": ["kita", "minami", "../x", ".hidden"], "current": "kita"}}

    def handler(req):
        if box["answer"] is None:
            raise httpx.ConnectError("no network")
        assert req.headers.get("x-seed-invite") == "483271"
        return httpx.Response(200, json=box["answer"])

    real = seed_client.Client
    monkeypatch.setattr(
        seed_client,
        "Client",
        lambda s, t, lg="en", **kw: real(
            s, t, lg, transport=httpx.MockTransport(handler), invite=kw.get("invite")
        ),
    )
    app.box = box
    return app


def sheet_names(app) -> list[str]:
    return [
        c.content for c in cards.project_sheet(app).content.content.controls if isinstance(c, ft.TextButton)
    ]


def test_phone_remembers_the_pc_fields_and_shows_them_offline(linked, seedfolder):
    app = linked
    assert run(home_pc.fetch(app)) == ["kita", "minami"]  # 道の外を指す名は使わない
    data = json.loads((seedfolder / home_pc.FIELDS_FILE).read_text(encoding="utf-8"))
    assert data == {"url": HOME, "fields": ["kita", "minami"], "current": "kita"}
    app.box["answer"] = None  # 畑で網が無い
    assert run(home_pc.fetch(app)) is None
    names = sheet_names(app)
    assert app.t("project_whole") in names and "kita" in names and "minami" in names


def test_phone_choosing_a_field_keeps_records_under_it(linked, seedfolder):
    app = linked
    run(home_pc.fetch(app))
    run(app.choose_field("minami"))
    assert (seedfolder / "fields" / "minami" / "observations").is_dir()
    assert settings_mod.read_field(seedfolder) == "minami"
    assert app.field_name == "minami" and app.folder.root == seedfolder / "fields" / "minami"
    assert not (seedfolder / "fields" / "kita").exists()  # 選んだ物だけ置く
    # 写真と動画は選んだ畑の名を付けて送る
    assert talk.transport(app, "server").field == "minami"


def test_phone_does_not_make_fields_the_pc_does_not_have(linked, seedfolder):
    app = linked
    run(home_pc.fetch(app))
    run(app.choose_field("nanika"))
    assert not (seedfolder / "fields" / "nanika").exists() and settings_mod.read_field(seedfolder) == ""


def test_records_from_before_a_field_stay_in_the_whole_project(linked, seedfolder):
    """畑を選ぶ前にスマートフォンの根に入った記録は、そのまま「プロジェクト全体」に出す。"""
    from seed.app import gallery

    app = linked
    folder = Folder(seedfolder)
    cli.prepare(folder)
    obs = cli.ingest(folder, [make_jpeg(seedfolder.parent / "in" / "a.jpg")], "text", "ja")
    obs.reading = [Line("overall", "根の記録の読み", 0.8)]
    obs.write(folder.observation_path(obs))
    run(home_pc.fetch(app))
    run(app.choose_field("kita"))
    run(app.choose_field(""))
    assert app.whole
    assert [n for n, _ in app.whole_parts()] == ["kita", app.t("field_root")]
    shown = texts(gallery.view(app))
    assert app.t("field_root") in shown
    said = texts(talk.view(app))
    assert app.t("field_root") in said and "根の記録の読み" in "\n".join(said)


def test_pc_field_panel_is_as_before(seedfolder):
    """PC は今の形のまま（§5.12）: 板の畑は fields/ の下のフォルダー。覚えた並びは見ない。"""
    app = pc(seedfolder)
    app.settings.set_home(HOME)
    app.settings.save()
    (seedfolder / home_pc.FIELDS_FILE).write_text(
        json.dumps({"url": HOME, "fields": ["kita"], "current": ""}), encoding="utf-8"
    )
    assert "kita" not in sheet_names(app)


def test_six_digits_in_talk_fetches_the_fields(seedfolder, monkeypatch):
    monkeypatch.delenv("SEED_SERVER_URL", raising=False)
    app = phone(seedfolder)
    app.settings.set_home(HOME)
    app.state["await_invite"] = app.state["invite_digits"] = True
    run(talk.take_invite(app, "483 271"))
    assert app.settings.home_invite == "483271" and not app.settings.invite
    assert home_pc.fetch in app.page.tasks
