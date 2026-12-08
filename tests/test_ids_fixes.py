"""ID を替える所の検査の指摘（検-120〜123）を直した形。

検-120: 開いた記録と使う秘密は、ids.toml の今の ID でなく、記録から決まる（アプリの窓、話すの子、家のサーバーの子、
読むだけの settings.load）。検-121: 網の答えを待つ間に ID を替えても、待つ前の ID に書く。
検-122: 形の違う ids.toml は書かずに止め、初めの ID は印 first で決める。検-123: 小さい物。
家は tmp の home（HOME を替える）。本物の ~/.config/seed は触らない。網には出ない。
"""

import asyncio
import os
import stat
import tomllib

import pytest
from test_app import FakePage

from seed import fields as fields_mod
from seed import ids
from seed import settings as settings_mod
from seed.app import hold_link
from seed.app import main as app_main
from seed.app.main import App
from seed.client import ClientError
from seed.records import Folder

A = "https://a.test"
B = "https://b.test"
HOLD = "https://hold.test"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("LANGUAGE", "ja")
    for k in ("SEED_IDS", "SEED_CREDENTIALS", "SEED_FIELDS", "SEED_FOLDER", "SEED_SERVER_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.chdir(tmp_path)  # 今いるフォルダーに seed.toml が無い所
    ids._TOLD.clear()
    return h


def base(home):
    return home / ".config" / "seed"


def make_app(folder=None) -> App:
    a = App(FakePage(), folder)
    a.lang = "ja"
    return a


def two_ids(home, first_server=HOLD, other_server=HOLD, first_folder=None):
    """初めの ID（家庭菜園）と足した ID（仲間の畑）。どちらも同じ送り先に、別の token で入っている。今は仲間の畑。"""
    st = settings_mod.load(first_folder)
    st.server_url, st.invite = first_server, "token-katei"
    st.save()
    it = ids.add("仲間の畑")
    st2 = settings_mod.load(fields_mod.resolve())
    st2.server_url, st2.invite = other_server, "token-nakama"
    st2.save()
    return it


def cred_of(home, ident: str | None) -> dict:
    place = base(home) if ident is None else base(home) / "ids" / ident
    return settings_mod.read_credentials(place / "credentials.toml")


# ---------------------------------------------------------------- 検-120 記録と秘密を合わせる


def test_opening_the_first_ids_record_from_its_folder_uses_its_secrets(home, monkeypatch):
    """今の ID が仲間の畑でも、初めの ID の記録の中で開けば、初めの ID の秘密（検-120 の 1、K1）。"""
    it = two_ids(home)
    assert ids.load_ids().now.id == it.id
    monkeypatch.chdir(home / "seed")  # 記録のフォルダーの中で `seed app`
    app = make_app()
    first = ids.load_ids().first
    assert app.project == home / "seed" and app.ident == first.id
    assert app.settings.credentials == base(home) / "credentials.toml"
    with app.client() as c:
        assert c.invite == "token-katei"
    badge = app.view("/photos", []).appbar.actions[-1]
    assert badge.tooltip == "今の ID: はじめの ID（押すと替えられます）"
    assert ids.load_ids().now.id == it.id  # 開くだけでは今の ID を書き替えない
    monkeypatch.chdir(home)
    app2 = make_app(str(home / "seed"))  # `seed app --folder ~/seed`
    assert app2.ident == first.id
    with app2.client() as c:
        assert c.invite == "token-katei"


def test_folder_of_no_id_opens_with_the_current_id(home, tmp_path):
    it = two_ids(home)
    app = make_app(str(tmp_path / "elsewhere"))
    assert app.ident == it.id
    assert app.settings.credentials == base(home) / "ids" / it.id / "credentials.toml"


def test_another_process_switching_does_not_move_this_window(home):
    """ほかの窓が今の ID を替えても、この窓の開き直し・話すの子・家のサーバーの読み方は、この記録の秘密（K2）。"""
    from seed import local

    it = two_ids(home)
    first = ids.load_ids().first
    ids.use(first.id)
    app = make_app()
    ids.use(it.id)  # ほかの窓が替えた
    env = local.talk_env(app.folder, app.ident)
    assert env["SEED_CREDENTIALS"] == str(base(home) / "credentials.toml")
    assert env["SEED_FIELDS"] == str(base(home) / "fields.toml")
    env = local.talk_env(app.folder)  # ident を渡さなくても、記録から
    assert env["SEED_CREDENTIALS"] == str(base(home) / "credentials.toml")
    app.open_folder(str(app.project))  # 畑を選ぶ・切り替える時に呼ぶ物
    with app.client() as c:
        assert c.invite == "token-katei"
    assert app.settings.credentials == base(home) / "credentials.toml"
    st = settings_mod.load(home / "seed", create=False)  # seed home の子と seed mcp の読み方
    assert st.credentials == base(home) / "credentials.toml" and st.invite == "token-katei"
    other = settings_mod.load(home / f"seed-{it.id}", create=False)
    assert other.invite == "token-nakama"


def test_home_child_gets_this_windows_secrets(home, monkeypatch):
    from seed import homerun
    from seed.app import pc_rows

    got = {}

    class Child:
        state = "running"
        url = "http://192.0.2.1:8800"
        lines: tuple = ()

        def stop(self):
            got["stopped"] = True

    def start(project, port=homerun.PORT, host=None, env=None):
        got["env"] = env
        return Child()

    monkeypatch.setattr(homerun.HomeChild, "start", staticmethod(start))
    monkeypatch.setattr(homerun, "already", lambda port: None)
    it = two_ids(home)
    ids.use(ids.load_ids().first.id)
    app = make_app()
    ids.use(it.id)  # ほかの窓が替えた
    monkeypatch.setattr(pc_rows, "START_WAIT_S", 0)
    run(pc_rows.home_start(app))
    assert got["env"]["SEED_CREDENTIALS"] == str(base(home) / "credentials.toml")
    assert got["env"]["SEED_FIELDS"] == str(base(home) / "fields.toml")
    # ID を替えると、前の ID の記録を受けている子は止める（検-123 の 5）
    run(app.switch_id(it.id))
    assert got.get("stopped") and app.pc["home"] is None


def test_first_ids_folder_opened_by_hand_is_kept_and_comes_back(home, tmp_path):
    """--folder で開いた初めの ID の記録は、ID を足す時に初めの ID の物と覚え、戻ると開く（検-120 の 4、検-123 の 1、K4）。"""
    mine = tmp_path / "hatake"
    app = make_app(str(mine))
    assert run(app.add_id("試し")) is None
    it = ids.load_ids().now
    first = ids.load_ids().first
    assert [f.path for f in fields_mod.load_fields(base(home) / "fields.toml").fields] == [mine]
    # 足した ID の記録は hatake と重ねない
    assert "重なります" in run(app.add_id("三", str(mine / "in")))
    run(app.switch_id(first.id))
    assert app.project == mine and not (home / "seed" / "seed.toml").exists()
    run(app.switch_id(it.id))
    run(app.open_other_folder(str(mine)))  # 足した ID からは開かない
    assert app.project != mine
    assert "丸い印から「はじめの ID」に替えてください" in app.page.dialogs[-1].content.value


def test_switching_away_keeps_a_loose_folder_with_this_id(home, tmp_path):
    it = two_ids(home)
    ids.use(ids.load_ids().first.id)
    loose = tmp_path / "loose"
    app = make_app(str(loose))
    assert app.ident == ids.load_ids().first.id
    run(app.switch_id(it.id))
    assert ids.owner_of(loose).id == ids.load_ids().first.id
    run(app.switch_id(ids.load_ids().first.id))
    assert app.project == loose


def test_cli_in_a_record_folder_uses_that_ids_secrets(home, monkeypatch):
    """記録のフォルダーの中で打つ命令は、その記録を持つ ID の秘密（Meta の鍵の様に設定を渡さず読む所も）。"""
    from seed import cli

    two_ids(home)
    monkeypatch.chdir(home / "seed")
    monkeypatch.delenv("SEED_CREDENTIALS", raising=False)
    assert cli.main(["marks"]) in (0, 1, None)
    assert os.environ["SEED_CREDENTIALS"] == str(base(home) / "credentials.toml")


# ---------------------------------------------------------------- 検-121 待つ間に ID を替える


def test_claim_while_switching_writes_to_the_id_it_was_typed_for(home, monkeypatch):
    """8 桁を token に替える間に ID を替えても、token は打った ID に置き、替えた先は触らない（K3）。"""
    from seed.app import settings_form, talk

    st = settings_mod.load()
    st.server_url = A
    st.save()
    it = ids.add("試し")
    st2 = settings_mod.load(fields_mod.resolve())
    st2.server_url, st2.invite = B, "token-b"
    st2.save()
    ids.use(ids.load_ids().first.id)
    app = make_app()
    seen = {}

    def slow_claim(app_, url, code):
        seen["server"] = app_.settings.server  # 別の糸の中でも、打った時の ID の送り先
        ids.use(it.id)
        app.reopen()
        seen["after"] = app_.settings.server
        return "ok", {"token": "token-from-a", "name": "x", "expires": "y"}

    monkeypatch.setattr(settings_form, "claim_pickup", slow_claim)
    monkeypatch.setattr(settings_form, "wants_claim", lambda *a: True)
    run(talk.take_invite(app, "12345678"))
    assert seen == {"server": A, "after": A}
    assert app.settings.server == B and app.settings.invite == "token-b"
    b = cred_of(home, it.id)
    assert b["invite"] == "token-b" and b["invite_url"] == B
    a = cred_of(home, None)
    assert a["invite"] == "token-from-a" and a["invite_url"] == A
    with app.client() as c:
        assert (c.base, c.invite) == (B, "token-b")


def test_find_home_while_switching_leaves_the_new_id_alone(home, monkeypatch):
    """PC を探す間に ID を替えても、替えた先の送り先と token は変えない（K7）。"""
    from seed import discover
    from seed.app import talk

    it = two_ids(home)
    first = ids.load_ids().first
    ids.use(first.id)
    app = make_app()

    def slow_find():
        ids.use(it.id)
        app.reopen()
        return "http://192.0.2.10:8800"

    monkeypatch.setattr(discover, "find_home", slow_find)
    run(talk.find_home(app))
    b = settings_mod.load(home / f"seed-{it.id}", create=False)
    assert (b.server_url, b.invite, b.read) == (HOLD, "token-nakama", app.settings.read)
    assert app.settings.server_url == HOLD and app.settings.read != "server"
    assert not app.state.get("await_invite")
    a = settings_mod.load(home / "seed", create=False)
    assert a.server_url == HOLD and a.invite == "token-katei"  # 押した ID にも書かない（探し直せる）
    assert not a.home_url and not b.home_url


def test_find_home_without_switching_still_saves(home, monkeypatch):
    from seed import discover
    from seed.app import talk

    app = make_app()
    monkeypatch.setattr(discover, "find_home", lambda: "http://192.0.2.10:8800")
    before = (app.settings.server_url, app.settings.invite, app.settings.read)
    run(talk.find_home(app))
    # 家の PC の欄にだけ書く（外のサーバーと読む所は替えない。設計書 §5.34 の 2）
    assert app.settings.home_url == "http://192.0.2.10:8800"
    assert (app.settings.server_url, app.settings.invite, app.settings.read) == before
    assert settings_mod.load(app.project, create=False).home_url == "http://192.0.2.10:8800"
    assert app.state.get("await_invite") and app.state.get("invite_digits")


class Refuse:
    """app.client() の替わり。送っている間に hook（ID を替える）を呼び、401 で断る。"""

    hook = None

    def __init__(self, url, token, lang="en", invite="", **kw):
        self.url, self.invite = url, invite

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def hold_photos(self, photos, record=None, observation=None):
        if Refuse.hook is not None:
            hook, Refuse.hook = Refuse.hook, None
            hook()
        raise ClientError("hold_token", "expired", status=401)

    def connect_window(self):
        return self.hold_photos([])


def test_expired_token_after_switch_is_forgotten_on_the_old_id(home, monkeypatch):
    """送る間に ID を替えて 401 が返ったら、消すのは送った ID の token。替えた先の話すには出さない。"""
    it = two_ids(home)
    ids.use(ids.load_ids().first.id)
    app = make_app()
    monkeypatch.setattr(app_main, "Client", Refuse)
    p = app.folder.root / "photos" / "2026-11-29" / "a.jpg"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"a" * 10)
    hold_link.add_unsent(app.folder, "obs-a", ["photos/2026-11-29/a.jpg"])

    def switch():
        ids.use(it.id)
        app.reopen()

    Refuse.hook = switch
    run(hold_link.resend(app))
    assert cred_of(home, None).get("invite", "") == ""  # 断られた ID の token は消える
    assert cred_of(home, it.id)["invite"] == "token-nakama"  # 替えた先は残る
    assert app.settings.invite == "token-nakama"
    assert app.state.get("talk", []) == []  # 替えた先の話すに、前の ID の結果を出さない


def test_connect_after_switch_writes_to_the_old_id(home, monkeypatch):
    it = two_ids(home)
    ids.use(ids.load_ids().first.id)
    app = make_app()
    monkeypatch.setattr(app_main, "Client", Refuse)

    def switch():
        ids.use(it.id)
        app.reopen()

    Refuse.hook = switch
    run(hold_link.connect(app))
    assert cred_of(home, None).get("invite", "") == ""
    assert cred_of(home, it.id)["invite"] == "token-nakama"
    assert app.state.get("talk", []) == []


def test_hold_check_while_switching_remembers_on_the_old_id(home, monkeypatch):
    from seed import client
    from seed.app import talk

    it = two_ids(home, first_server=A, other_server=B)
    ids.use(ids.load_ids().first.id)
    app = make_app()
    app.settings.read = "server"
    monkeypatch.setattr(talk, "read_via", lambda a: "server")

    def is_hold(url):
        ids.use(it.id)
        app.reopen()
        return url == A

    monkeypatch.setattr(client, "is_hold", is_hold)
    monkeypatch.setattr(client, "_HOLD", {})
    assert run(hold_link.hold_server(app)) is False  # 替えた先（B）は預かりと知らない
    assert cred_of(home, None).get(hold_link.HOLD_KEY) == A
    assert hold_link.HOLD_KEY not in cred_of(home, it.id)


# ---------------------------------------------------------------- 検-122 形の違う ids.toml


def three(home):
    two_ids(home)
    ids.add("三つ目")
    got = ids.load_ids()
    return ids.ids_path(), got


def test_bad_row_makes_the_list_broken_and_nothing_is_written(home):
    p, got = three(home)
    first, second, third = (i.id for i in got.items)
    bad = p.read_text(encoding="utf-8").replace(f'id = "{first}"', 'id = "MyFirst"')
    p.write_text(bad, encoding="utf-8")
    ids._TOLD.clear()
    now = ids.load_ids()
    assert now.broken and now.items == []
    assert ids.dir_of(now, second) == base(home)  # 読めない間は初めの ID として動く
    for fn in (lambda: ids.use(third), lambda: ids.add("四"), lambda: ids.remove(second)):
        with pytest.raises(ids.IdsUnreadable):
            fn()
    assert p.read_text(encoding="utf-8") == bad
    assert (base(home) / "ids" / second / "credentials.toml").exists()


def test_misspelled_table_is_broken_not_empty(home):
    p, _got = three(home)
    text = "# 自分の覚え書き\n" + p.read_text(encoding="utf-8").replace("[[id]]", "[[ids]]")
    p.write_text(text, encoding="utf-8")
    ids._TOLD.clear()
    assert ids.load_ids().broken
    with pytest.raises(ids.IdsUnreadable):
        ids.add("四つ目")
    assert p.read_text(encoding="utf-8") == text


@pytest.mark.parametrize(
    "change",
    [
        lambda t, f: t + '\n[[id]]\nid = "' + f + '"\n',  # 二つ目の同じ番号
        lambda t, f: t.replace('name = "仲間の畑"', "name = 3"),  # 字でない名
        lambda t, f: t + "\n[other]\nx = 1\n",  # 知らない表
        lambda t, f: t.replace("[[id]]", "id = 1\n[[x]]", 1),  # id が並びでない
    ],
)
def test_other_wrong_shapes_are_broken(home, change):
    p, got = three(home)
    p.write_text(change(p.read_text(encoding="utf-8"), got.items[1].id), encoding="utf-8")
    ids._TOLD.clear()
    assert ids.load_ids().broken


def test_first_is_marked_not_the_order(home):
    p, got = three(home)
    first = got.first.id
    data = tomllib.loads(p.read_text(encoding="utf-8"))
    assert data["first"] == first
    # 段の並びを替えても、初めの ID は印の物
    rows = p.read_text(encoding="utf-8").split("\n[[id]]\n")
    p.write_text("\n[[id]]\n".join([rows[0], rows[2], rows[1], rows[3]]), encoding="utf-8")
    now = ids.load_ids()
    assert now.first.id == first and now.items[0].id != first
    assert ids.dir_of(now, now.items[0].id) == base(home) / "ids" / now.items[0].id
    # 初めの ID の段を消すと、二番目が初めの ID の置き場を指す事は無く、読めない一覧になる
    text = p.read_text(encoding="utf-8")
    start = text.index(f'id = "{first}"')
    head = text.rindex("[[id]]", 0, start)
    nxt = text.find("[[id]]", start)
    p.write_text(text[:head] + (text[nxt:] if nxt >= 0 else ""), encoding="utf-8")
    ids._TOLD.clear()
    assert ids.load_ids().broken


def test_old_list_without_first_reads_only_with_one_row(home):
    """first の無い一覧は、段が一つなら読む。二つ以上は並びで決めず、形が違うとする（検-122 の確かめ直し）。"""
    p = ids.ids_path()
    p.parent.mkdir(parents=True)
    p.write_text('current = "aaaaaaaa"\n\n[[id]]\nid = "aaaaaaaa"\n', encoding="utf-8")
    got = ids.load_ids()
    assert not got.broken and got.first.id == "aaaaaaaa"
    p.write_text(
        'current = "bbbbbbbb"\n\n[[id]]\nid = "aaaaaaaa"\n\n[[id]]\nid = "bbbbbbbb"\n', encoding="utf-8"
    )
    ids._TOLD.clear()
    assert ids.load_ids().broken


def test_switching_keeps_notes_and_unknown_keys(home):
    p, got = three(home)
    third = got.items[2].id
    text = '# 自分の覚え書き\nnote = "手で書いた"  # 行の後ろ\n' + p.read_text(encoding="utf-8").replace(
        'name = "仲間の畑"', 'name = "仲間の畑"\ncolor = "green"'
    )
    p.write_text(text, encoding="utf-8")
    ids.use(third)
    left = p.read_text(encoding="utf-8")
    assert "# 自分の覚え書き" in left and "# 行の後ろ" in left and 'color = "green"' in left
    assert tomllib.loads(left)["current"] == third
    ids.add("四つ目")  # 書き直しても、知らない鍵は残す（注釈は書き直しで消える）
    data = tomllib.loads(p.read_text(encoding="utf-8"))
    assert data["note"] == "手で書いた"
    assert next(r for r in data["id"] if r["name"] == "仲間の畑")["color"] == "green"


# ---------------------------------------------------------------- 検-123 小さい物


def test_remove_keeps_the_list_when_the_secret_cannot_be_deleted(home):
    it = two_ids(home)
    place = base(home) / "ids" / it.id
    app = make_app()
    os.chmod(place, 0o500)
    try:
        with pytest.raises(OSError):
            ids.remove(it.id)
        assert ids.load_ids().get(it.id) is not None
        run(app.remove_id(it.id))
        assert "外せませんでした" in app.page.dialogs[-1].content.value
        assert ids.load_ids().get(it.id) is not None and app.ident == it.id
    finally:
        os.chmod(place, 0o700)
    assert stat.S_IMODE((place / "credentials.toml").stat().st_mode) == 0o600
    run(app.remove_id(it.id))
    assert ids.load_ids().get(it.id) is None and not (place / "credentials.toml").exists()
    assert app.ident == ids.load_ids().first.id


def test_remove_dialog_says_the_hold_entrance_stays(home):
    from seed.app import cards

    app = make_app()
    assert run(app.add_id("試し")) is None
    dlg = cards.id_remove_dialog(app, app.ident_now)
    assert "「アプリの入口」" in dlg.content.value


def test_broken_list_shows_on_the_badge(home):
    p = ids.ids_path()
    p.parent.mkdir(parents=True)
    p.write_text("current = [broken", encoding="utf-8")
    app = make_app()
    badge = app.view("/photos", []).appbar.actions[-1]
    assert badge.icon.content.value == "!"
    assert badge.tooltip == "ID の一覧のファイルが読めません。はじめの ID で開いています。"


def test_two_writers_do_not_drop_an_id(home, monkeypatch):
    """読んだ後にほかの過程が ID を足しても、読み直してから足す（検-123 の 6）。"""
    it = ids.add("一")
    real = ids.load_ids
    race = {"n": 0, "at": 1, "id": "cccccccc"}

    def racing(path=None):
        got = real(path)
        race["n"] += 1
        if race["n"] == race["at"]:  # 書く前に読んだ直後、ほかの過程が書いた
            other = real(path)
            other.items.append(ids.Ident(race["id"], "ほか", f"~/{race['id']}"))
            ids.save_ids(other)
        return got

    monkeypatch.setattr(ids, "load_ids", racing)
    ids.use(it.id)
    got = real()
    assert got.get("cccccccc") is not None and got.current == it.id
    race.update(n=0, at=2, id="dddddddd")  # add は一度目に下見で読み、二度目に書く前に読む
    added = ids.add("二")
    got = real()
    assert {i.id for i in got.items} >= {"cccccccc", "dddddddd", it.id, added.id}
    assert race["n"] >= 3  # 読み直した


def test_stale_save_is_refused(home):
    ids.add("一")
    stale = ids.load_ids()
    ids.add("二")
    with pytest.raises(ids._Changed):
        ids.save_ids(stale)


def test_talk_env_for_a_folder_object(home):
    from seed import local

    it = two_ids(home)
    env = local.talk_env(Folder(home / f"seed-{it.id}"))
    assert env["SEED_CREDENTIALS"] == str(base(home) / "ids" / it.id / "credentials.toml")
