"""ID を替える（設計書 §5.28）。ids.toml、ID ごとの置き場、送り先と token の分け、アプリの丸い印。

家は tmp の home（HOME を替える）。本物の ~/.config/seed は触らない。SEED_IDS、SEED_CREDENTIALS、SEED_FIELDS、
SEED_FOLDER は外し、既定の道（~/.config/seed/ と ~/seed）を tmp の家の中で確かめる。
"""

import asyncio
import hashlib
import stat
import tomllib
from typing import ClassVar

import flet as ft
import pytest
from test_app import FakePage, texts, walk

from seed import fields as fields_mod
from seed import ids
from seed import settings as settings_mod
from seed.app import hold_link
from seed.app import main as app_main
from seed.app.main import App

A = "https://a.test"
B = "https://b.test"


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


def first_with(home, server: str, invite: str) -> settings_mod.Settings:
    """初めの ID の記録（~/seed）に送り先と招待コードを置く。"""
    st = settings_mod.load()
    st.server_url = server
    st.invite = invite
    st.save()
    return st


# ---------------------------------------------------------------- 道


def test_no_ids_toml_paths_are_as_today(home):
    assert settings_mod.credentials_path() == base(home) / "credentials.toml"
    assert fields_mod.fields_path() == base(home) / "fields.toml"
    assert settings_mod.default_folder() == home / "seed"
    assert fields_mod.resolve() == home / "seed"
    got = ids.load_ids()
    assert got.items == [] and got.now is None and not got.broken
    st = settings_mod.load()
    assert st.credentials == base(home) / "credentials.toml" and st.project == home / "seed"
    assert not ids.ids_path().exists()  # 読むだけでは作らない


def test_add_id_has_its_own_place(home):
    first = first_with(home, A, "token-a")
    it = ids.add("試し")
    got = ids.load_ids()
    assert [i.id for i in got.items][1] == it.id and got.current == it.id
    assert got.is_first(got.items[0].id) and got.items[0].folder == ""  # 初めの ID は今の形のまま
    place = base(home) / "ids" / it.id
    record = home / f"seed-{it.id}"
    assert it.folder == f"~/seed-{it.id}" and record.is_dir() and (record / "seed.toml").is_file()
    assert settings_mod.credentials_path() == place / "credentials.toml"
    assert fields_mod.fields_path() == place / "fields.toml"
    assert stat.S_IMODE((place / "credentials.toml").stat().st_mode) == 0o600
    assert fields_mod.resolve() == record and settings_mod.default_folder() == record
    st = settings_mod.load(fields_mod.resolve())
    assert st.invite == "" and st.token and st.token != first.token  # 前の ID の秘密は写さない
    text = (place / "credentials.toml").read_text(encoding="utf-8")
    assert "token-a" not in text and first.token not in text
    # 初めの ID の物はそのまま
    assert (base(home) / "fields.toml").exists() is False
    assert "token-a" in (base(home) / "credentials.toml").read_text(encoding="utf-8")
    assert "secret" not in ids.ids_path().read_text(encoding="utf-8")


def test_add_id_with_a_chosen_folder(home, tmp_path):
    it = ids.add("畑の友", tmp_path / "friend")
    assert ids.load_ids().get(it.id).path == tmp_path / "friend"
    assert fields_mod.resolve() == tmp_path / "friend"


def test_record_folder_overlap_is_refused(home, tmp_path):
    for bad in (home / "seed", home / "seed" / "sub", home):  # 同じ、中、外
        with pytest.raises(ids.FolderOverlap):
            ids.add("重なる", bad)
    assert not ids.ids_path().exists()  # 何も書かない
    one = ids.add("一", tmp_path / "one")
    with pytest.raises(ids.FolderOverlap) as e:
        ids.add("二", tmp_path / "one" / "inner")
    assert e.value.other.id == one.id
    assert len(ids.load_ids().items) == 2
    # 初めの ID の畑の一覧にあるフォルダーとも重ねない
    ids.use(ids.load_ids().first.id)
    fields_mod.remember_folder(tmp_path / "proj")
    with pytest.raises(ids.FolderOverlap):
        ids.add("三", tmp_path / "proj")


def test_switch_follows_and_env_wins(home, tmp_path, monkeypatch):
    it = ids.add("試し")
    first = ids.load_ids().first
    ids.use(first.id)
    assert settings_mod.credentials_path() == base(home) / "credentials.toml"
    assert fields_mod.fields_path() == base(home) / "fields.toml"
    assert settings_mod.default_folder() == home / "seed"
    ids.use(it.id)
    assert settings_mod.credentials_path() == base(home) / "ids" / it.id / "credentials.toml"
    monkeypatch.setenv("SEED_CREDENTIALS", str(tmp_path / "c.toml"))
    monkeypatch.setenv("SEED_FIELDS", str(tmp_path / "f.toml"))
    monkeypatch.setenv("SEED_FOLDER", str(tmp_path / "f"))
    assert settings_mod.credentials_path() == tmp_path / "c.toml"
    assert fields_mod.fields_path() == tmp_path / "f.toml"
    assert settings_mod.default_folder() == tmp_path / "f"
    with pytest.raises(KeyError):
        ids.use("zzzzzzzz")


def test_unknown_current_is_the_first(home):
    ids.add("試し")
    text = ids.ids_path().read_text(encoding="utf-8")
    cur = ids.load_ids().current
    ids.ids_path().write_text(text.replace(cur, "nosuchid0", 1), encoding="utf-8")
    assert settings_mod.credentials_path() == base(home) / "credentials.toml"


def test_bad_id_never_becomes_a_path(home):
    ids.ids_path().parent.mkdir(parents=True)
    ids.ids_path().write_text(
        'current = "../../x"\n\n[[id]]\nid = "first0001"\n\n[[id]]\nid = "../../x"\nfolder = "/tmp/x"\n',
        encoding="utf-8",
    )
    got = ids.load_ids()
    # 道に使えない番号の段が在る一覧は、形が違う物として読まない（読み飛ばして書くと段が消える。検-122）
    assert got.broken and got.items == []
    assert settings_mod.credentials_path() == base(home) / "credentials.toml"


# ---------------------------------------------------------------- 送り先と token


def test_token_goes_only_to_its_own_destination(home):
    first_with(home, A, "token-a")
    it = ids.add("試し")
    st = settings_mod.load(fields_mod.resolve())
    st.server_url = B
    st.invite = "token-b"
    st.save()
    ids.use(ids.load_ids().first.id)
    a = settings_mod.load(fields_mod.resolve())
    assert (a.server, a.invite) == (A, "token-a") and a.invite_for(B) == ""
    ids.use(it.id)
    b = settings_mod.load(fields_mod.resolve())
    assert (b.server, b.invite) == (B, "token-b")
    assert b.invite_for(A) == "" and "token-a" not in repr(b.__dict__)
    # 今の ID が B でも、A の記録を開けば A の ID の秘密（記録が秘密を決める。検-120）
    own = settings_mod.load(home / "seed")
    assert own.credentials == base(home) / "credentials.toml" and (own.server, own.invite) == (A, "token-a")
    # B の秘密で A の記録を読んでも、B の token は A へ送らない（invite_url の組）
    cross = settings_mod.load(home / "seed", credentials=base(home) / "ids" / it.id / "credentials.toml")
    assert cross.server == A and cross.invite == ""


class Recorder:
    """app.client() の替わり。作った時の送り先と token を覚え、写真は全部届いた事にする。"""

    made: ClassVar[list[tuple[str, str]]] = []
    hook = None

    def __init__(self, url, token, lang="en", invite="", **kw):
        self.url, self.invite = url, invite
        Recorder.made.append((url, invite))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def hold_photos(self, photos, record=None, observation=None):
        if Recorder.hook is not None:
            hook, Recorder.hook = Recorder.hook, None
            hook()
        return {
            "observation": "o1",
            "files": [{"sha256": hashlib.sha256(b).hexdigest()} for _n, b in photos],
        }


@pytest.fixture
def recorder(monkeypatch):
    Recorder.made = []
    Recorder.hook = None
    monkeypatch.setattr(app_main, "Client", Recorder)
    return Recorder


def make_app() -> App:
    a = App(FakePage(), None)
    a.lang = "ja"
    return a


def test_app_send_path_keeps_the_id_it_started_with(home, recorder):
    first_with(home, A, "token-a")
    it = ids.add("試し")
    st = settings_mod.load(fields_mod.resolve())
    st.server_url, st.invite = B, "token-b"
    st.save()
    ids.use(ids.load_ids().first.id)
    app = make_app()
    assert app.project == home / "seed" and app.settings.invite == "token-a"
    folder = app.folder
    for n in ("a", "b"):
        p = folder.root / "photos" / "2026-11-29" / f"{n}.jpg"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(n.encode() * 10)
        hold_link.add_unsent(folder, f"obs-{n}", [f"photos/2026-11-29/{n}.jpg"])

    def switch() -> None:  # 一件目を送っている間に ID を替える
        ids.use(it.id)
        app.reopen()

    recorder.hook = switch
    out = hold_link.deliver(app, folder)
    assert out["sent"] == 2 and out["left"] == 0
    assert recorder.made == [(A, "token-a"), (A, "token-a")]  # 二件目も始めの ID の送り先と token
    # 替えた後のアプリは、新しい ID の送り先と token だけ
    assert app.project == home / f"seed-{it.id}" and app.settings.server == B
    with app.client() as c:
        assert (c.url, c.invite) == (B, "token-b")
    assert all(inv != "token-a" for url, inv in recorder.made if url == B)
    # 送り直しの一覧は記録のフォルダーの中なので、ID と一緒に替わる
    assert hold_link.unsent(app.folder) == []


# ---------------------------------------------------------------- 外す


def test_remove_from_device(home):
    it = ids.add("試し")
    place = base(home) / "ids" / it.id
    record = home / f"seed-{it.id}"
    ids.remove(it.id)
    assert not (place / "credentials.toml").exists()
    assert record.is_dir() and (record / "seed.toml").is_file()  # 記録は残す
    got = ids.load_ids()
    assert got.get(it.id) is None and got.now is got.first
    assert settings_mod.credentials_path() == base(home) / "credentials.toml"
    with pytest.raises(ValueError):
        ids.remove(got.first.id)
    with pytest.raises(KeyError):
        ids.remove(it.id)


# ---------------------------------------------------------------- 読めない一覧


def test_unreadable_ids_toml_is_not_overwritten(home, capsys):
    p = ids.ids_path()
    p.parent.mkdir(parents=True)
    p.write_text("current = [broken", encoding="utf-8")
    assert settings_mod.credentials_path() == base(home) / "credentials.toml"
    assert fields_mod.fields_path() == base(home) / "fields.toml"
    settings_mod.credentials_path()
    assert capsys.readouterr().err.count("読めない") == 1  # 一度だけ知らせる
    assert ids.load_ids().broken
    for fn in (lambda: ids.add("試し"), lambda: ids.use("abcdefgh"), lambda: ids.remove("abcdefgh")):
        with pytest.raises(ids.IdsUnreadable):
            fn()
    assert p.read_text(encoding="utf-8") == "current = [broken"
    assert not (home / "seed-").exists()
    app = make_app()  # 落ちない。初めの ID で開く
    assert app.project == home / "seed"
    app.show_ids()
    assert any("ID の一覧のファイルが読めません" in x for x in texts(app.page.dialogs[-1]))
    run(app.switch_id("abcdefgh"))
    assert "ID の一覧のファイルが読めません" in app.page.dialogs[-1].content.value
    said = run(app.add_id("試し"))
    assert said and "読めません" in said
    assert p.read_text(encoding="utf-8") == "current = [broken"


# ---------------------------------------------------------------- アプリの丸い印


def buttons(control) -> dict:
    return {c.content: c for c in walk(control) if isinstance(c, ft.TextButton)}


def test_badge_lists_ids_and_switching_reopens(home):
    first_with(home, A, "token-a")
    app = make_app()
    badge = app.view("/photos", []).appbar.actions[-1]
    assert isinstance(badge.icon, ft.CircleAvatar) and badge.icon.content.value == "は"
    assert badge.tooltip == "今の ID: はじめの ID（押すと替えられます）"
    app.show_ids()
    sheet = app.page.dialogs[-1]
    got = buttons(sheet)
    assert got["はじめの ID"].disabled and got["はじめの ID"].icon == ft.Icons.CHECK
    assert "ID を足す" in got and "この端末から外す" not in got  # 初めの ID は外さない
    # 足す
    got["ID を足す"].on_click(None)
    dlg = app.page.dialogs[-1]
    assert isinstance(dlg, ft.AlertDialog)
    field = next(c for c in walk(dlg) if isinstance(c, ft.TextField))
    field.value = "試し"
    run(dlg.actions[-1].on_click(None))
    now = ids.load_ids().now
    assert now.name == "試し" and app.project == home / f"seed-{now.id}"
    assert app.settings.credentials == base(home) / "ids" / now.id / "credentials.toml"
    assert app.settings.invite == "" and app.settings.server != A
    assert app.view("/photos", []).appbar.actions[-1].icon.content.value == "試"
    # 戻す
    app.show_ids()
    got = buttons(app.page.dialogs[-1])
    assert got["試し"].disabled and not got["はじめの ID"].disabled and "この端末から外す" in got
    run(got["はじめの ID"].on_click(None))
    assert app.project == home / "seed" and app.settings.invite == "token-a"
    back = ids.load_ids()
    assert back.is_first(back.current)


def test_badge_add_refuses_overlap_and_remove(home):
    app = make_app()
    note = run(app.add_id("重なる", str(home / "seed")))
    assert note and "はじめの ID" in note and "重なります" in note
    assert run(app.add_id("試し")) is None
    it = ids.load_ids().now
    record = home / f"seed-{it.id}"
    app.show_ids()
    got = buttons(app.page.dialogs[-1])
    got["この端末から外す"].on_click(None)
    dlg = app.page.dialogs[-1]
    assert "記録（" in dlg.content.value and "残ります" in dlg.content.value
    run(dlg.actions[-1].on_click(None))
    assert ids.load_ids().get(it.id) is None and record.is_dir()
    assert not (base(home) / "ids" / it.id / "credentials.toml").exists()
    assert app.project == home / "seed"
    assert app.page.dialogs[-1].content.value == "この端末から外しました。記録のフォルダーは残っています。"


def boards(app) -> list:
    """今、画面に見えている下の板と窓（一言の SnackBar は除く）。"""
    return [d for d in app.page.shown if not isinstance(d, ft.SnackBar)]


def test_switching_from_the_sheet_closes_it_before_reopening(home):
    """板が閉じ終わる前に画面を作り直すと、Web で板が残った（前の印のまま）。"""
    other = ids.add("試し")
    ids.use(ids.load_ids().first.id)
    app = make_app()
    app.show_ids()
    run(buttons(app.page.dialogs[-1])["試し"].on_click(None))
    assert app.ident == other.id
    assert boards(app) == [] and app.page.stuck == []


def test_adding_from_the_dialog_closes_it_before_reopening(home):
    """足せたら、窓を閉じ終わってから開き直す（Web で窓が残り、「やめる」も効かなかった）。"""
    app = make_app()
    app.show_ids()
    buttons(app.page.dialogs[-1])["ID を足す"].on_click(None)
    dlg = app.page.dialogs[-1]
    next(c for c in walk(dlg) if isinstance(c, ft.TextField)).value = "試し"
    run(dlg.actions[-1].on_click(None))
    assert ids.load_ids().now.name == "試し"
    assert app.view("/photos", []).appbar.actions[-1].icon.content.value == "試"
    assert boards(app) == [] and app.page.stuck == []


def test_adding_fails_and_the_dialog_stays_until_cancel(home):
    """足せない時（一覧が読めず、丸い印は「!」）は窓を残して一言、「やめる」で閉じる。"""
    p = ids.ids_path()
    p.parent.mkdir(parents=True)
    p.write_text("current = [broken", encoding="utf-8")
    app = make_app()
    app.show_ids()
    buttons(app.page.dialogs[-1])["ID を足す"].on_click(None)
    dlg = app.page.dialogs[-1]
    run(dlg.actions[-1].on_click(None))
    assert boards(app) == [dlg] and any("読めません" in x for x in texts(dlg))
    dlg.actions[0].on_click(None)  # やめる
    assert boards(app) == [] and app.page.stuck == []


def test_removing_from_the_dialog_closes_it_before_reopening(home):
    app = make_app()
    assert run(app.add_id("試し")) is None
    app.show_ids()
    buttons(app.page.dialogs[-1])["この端末から外す"].on_click(None)
    dlg = app.page.dialogs[-1]
    run(dlg.actions[-1].on_click(None))
    assert app.ident == ids.load_ids().first.id
    assert boards(app) == [] and app.page.stuck == []


def test_talk_child_keeps_the_id_it_started_with(home):
    from seed import local

    it = ids.add("試し")
    env = local.talk_env(settings_mod.load(fields_mod.resolve()).records)
    place = base(home) / "ids" / it.id
    assert env["SEED_CREDENTIALS"] == str(place / "credentials.toml")
    assert env["SEED_FIELDS"] == str(place / "fields.toml")
    data = tomllib.loads(ids.ids_path().read_text(encoding="utf-8"))
    assert data["current"] == it.id


def test_videos_are_not_sent_after_the_id_changed_while_waiting(home, recorder, monkeypatch):
    import datetime as dt

    from seed.app import capture, talk

    first_with(home, A, "token-a")
    it = ids.add("試し")
    ids.use(ids.load_ids().first.id)
    app = make_app()
    capture.keep_video(app.folder.root, b"v", None, dt.datetime(2026, 11, 29, 9, 0, 0))
    sent = []
    monkeypatch.setattr(capture, "send_video_home", lambda *a: sent.append(a))

    async def wait_and_switch(a):  # 家のサーバーかを聞いている間に、ID を替える
        ids.use(it.id)
        a.reopen()
        return True

    monkeypatch.setattr(talk, "home_server", wait_and_switch)
    run(capture.send_pending_videos(app))
    assert sent == []  # 前の ID の動画を、新しい ID の送り先へ送らない
    assert app.settings.server != A


def test_another_ids_folder_does_not_open_here(home):
    app = make_app()
    assert run(app.add_id("試し")) is None
    run(app.open_other_folder(str(home / "seed")))  # はじめの ID の記録
    assert app.project != home / "seed"
    assert "丸い印から「はじめの ID」に替えてください" in app.page.dialogs[-1].content.value


def test_unnamed_id_gets_a_number(home):
    app = make_app()
    assert run(app.add_id("  ")) is None
    assert ids.load_ids().now.name == "ID 2"
