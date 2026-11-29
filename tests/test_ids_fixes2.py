"""ID を替える所の確かめ直しの残り（検-120〜123 の確かめ直し、確かめ-kensa22 の N1〜N5）。

検-120: 畑の一覧に畑のフォルダーが直に在る時も、そのプロジェクトの根はその ID の物（N2）。
検-121: 待つ間に A → B → A と替えて戻った窓が、古い秘密のまま後で保存して、書いた token を消さない（N3）。
検-122: first の行が無く段が二つ以上の一覧は、形が違うとして書かない（N5）。
検-123: 窓で ID を替える時に、--folder で開いた記録を畑の一覧の current にしない（N1）。
ほかの窓がこの窓の ID を外した後は、外した ID の秘密をまた作らず、はじめの ID で開き直す（N4）。
家は tmp の home（HOME を替える）。本物の ~/.config/seed は触らない。網には出ない。
"""

import asyncio

import pytest
from test_app import FakePage

from seed import fields as fields_mod
from seed import ids
from seed import settings as settings_mod
from seed.app import hold_link
from seed.app.main import App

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
    monkeypatch.chdir(tmp_path)
    ids._TOLD.clear()
    return h


def base(home):
    return home / ".config" / "seed"


def make_app(folder=None) -> App:
    a = App(FakePage(), folder)
    a.lang = "ja"
    return a


def two_ids(home, first_server=HOLD, other_server=HOLD, first_folder=None):
    """初めの ID（家庭菜園）と足した ID（仲間の畑）。今は仲間の畑。"""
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


def a_b_a(app, first: str, other: str) -> None:
    """待つ間に、この窓で A → B → A と替えて戻る。"""
    ids.use(other)
    app.reopen(other)
    ids.use(first)
    app.reopen(first)


# ---------------------------------------------------------------- 検-120 畑のフォルダーが直に在る一覧（N2）


def field_folder_listed(home, tmp_path):
    proj = tmp_path / "proj"
    st = settings_mod.load(proj)
    st.server_url, st.invite = HOLD, "token-katei"
    st.save()
    (proj / "fields" / "a").mkdir(parents=True)
    (proj / "fields" / "b").mkdir(parents=True)
    it = ids.add("仲間の畑")
    st2 = settings_mod.load(it.path)
    st2.server_url, st2.invite = HOLD, "token-nakama"
    st2.save()
    fields_mod.remember_folder(proj / "fields" / "a", base(home) / "fields.toml")
    assert ids.load_ids().now.id == it.id
    return proj, it


def test_field_folder_in_the_list_owns_its_project(home, tmp_path):
    proj, _it = field_folder_listed(home, tmp_path)
    first = ids.load_ids().first
    assert ids.owner_of(proj).id == first.id
    assert ids.owner_of(proj / "fields" / "b").id == first.id
    app = make_app(str(proj / "fields" / "a"))
    assert app.ident == first.id
    with app.client() as c:
        assert c.invite == "token-katei"
    st = settings_mod.load(proj, create=False)  # seed home の子、seed mcp の読み方
    assert st.credentials == base(home) / "credentials.toml" and st.invite == "token-katei"


def test_other_ids_cannot_take_a_field_of_that_project(home, tmp_path):
    proj, it = field_folder_listed(home, tmp_path)
    with pytest.raises(ids.FolderOverlap):
        ids.check_folder(ids.load_ids(), proj / "fields" / "b", skip=it.id)


# ---------------------------------------------------------------- 検-121 A → B → A と替えて戻る（N3）


def test_claim_after_switching_back_is_kept_by_a_later_save(home, monkeypatch):
    from seed.app import settings_form, talk

    st = settings_mod.load()
    st.server_url = A
    st.save()
    it = ids.add("試し")
    first = ids.load_ids().first.id
    ids.use(first)
    app = make_app()

    def slow_claim(app_, url, code, st=None):
        a_b_a(app, first, it.id)
        return "ok", {"token": "token-from-a", "name": "x", "expires": "y"}

    monkeypatch.setattr(settings_form, "claim_pickup", slow_claim)
    monkeypatch.setattr(settings_form, "wants_claim", lambda *a: True)
    run(talk.take_invite(app, "12345678"))
    assert cred_of(home, None)["invite"] == "token-from-a"
    assert app.settings.invite == "token-from-a"  # 戻った窓の設定にも
    app.settings.read = "local"  # この後、歯車で何かを替えて保存した
    app.settings.save()
    assert cred_of(home, None)["invite"] == "token-from-a"


def test_old_settings_do_not_drop_a_newer_token(home):
    """送り始めの設定は古い。戻った窓で入り直した新しい token を、401 の後に消さない。"""
    it = two_ids(home)
    first = ids.load_ids().first.id
    ids.use(first)
    app = make_app()
    st = app.settings  # 送り始めに持った設定
    a_b_a(app, first, it.id)
    app.settings.invite = "token-new"  # 戻ってから入り直した
    app.settings.save()
    assert hold_link.forget_token(app, "token-katei", st) is False
    assert cred_of(home, None)["invite"] == "token-new"
    assert app.settings.invite == "token-new"


def test_forgetting_after_switching_back_reaches_the_window(home):
    it = two_ids(home)
    first = ids.load_ids().first.id
    ids.use(first)
    app = make_app()
    st = app.settings
    a_b_a(app, first, it.id)
    assert hold_link.forget_token(app, "token-katei", st) is True
    assert cred_of(home, None).get("invite", "") == ""
    assert app.settings.invite == ""  # 窓が後で保存しても、消した token を戻さない
    app.settings.save()
    assert cred_of(home, None).get("invite", "") == ""


def test_hold_check_after_switching_back_is_kept(home, monkeypatch):
    from seed import client
    from seed.app import talk

    it = two_ids(home, first_server=A, other_server=B)
    first = ids.load_ids().first.id
    ids.use(first)
    app = make_app()
    app.settings.read = "server"
    monkeypatch.setattr(talk, "read_via", lambda a: "server")

    def is_hold(url):
        a_b_a(app, first, it.id)
        return url == A

    monkeypatch.setattr(client, "is_hold", is_hold)
    monkeypatch.setattr(client, "_HOLD", {})
    run(hold_link.hold_server(app))
    assert app.settings.cred_extra.get(hold_link.HOLD_KEY) == A
    app.settings.save()
    assert cred_of(home, None).get(hold_link.HOLD_KEY) == A


def test_pinned_write_does_not_rewrite_seed_toml(home, monkeypatch):
    """待ち始めの古い設定で seed.toml を書き戻さない（戻った窓で替えた物を残す）。"""
    from seed.app import settings_form, talk

    st = settings_mod.load()
    st.server_url = A
    st.save()
    it = ids.add("試し")
    first = ids.load_ids().first.id
    ids.use(first)
    app = make_app()

    def slow_claim(app_, url, code, st=None):
        a_b_a(app, first, it.id)
        app.settings.read = "local"  # 戻った窓の歯車で替えた
        app.settings.save()
        return "ok", {"token": "token-from-a", "name": "x", "expires": "y"}

    monkeypatch.setattr(settings_form, "claim_pickup", slow_claim)
    monkeypatch.setattr(settings_form, "wants_claim", lambda *a: True)
    run(talk.take_invite(app, "12345678"))
    assert settings_mod.load(home / "seed", create=False).read == "local"
    assert cred_of(home, None)["invite"] == "token-from-a"


# ---------------------------------------------------------------- 検-122 first の行が無い一覧（N5）


def write_rows(text: str) -> None:
    p = ids.ids_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    ids._TOLD.clear()


def test_two_rows_without_first_are_broken(home):
    write_rows('current = "bbbbbbbb"\n\n[[id]]\nid = "aaaaaaaa"\n\n[[id]]\nid = "bbbbbbbb"\n')
    before = ids.ids_path().read_text(encoding="utf-8")
    assert ids.load_ids().broken
    with pytest.raises(ids.IdsUnreadable):
        ids.use("aaaaaaaa")
    with pytest.raises(ids.IdsUnreadable):
        ids.add("三")
    assert ids.ids_path().read_text(encoding="utf-8") == before


def test_one_row_without_first_still_reads(home):
    write_rows('current = "aaaaaaaa"\n\n[[id]]\nid = "aaaaaaaa"\n')
    got = ids.load_ids()
    assert not got.broken and got.first.id == "aaaaaaaa"
    it = ids.add("二")  # 足すと first の行を書く
    got = ids.load_ids()
    assert not got.broken and got.first.id == "aaaaaaaa" and got.get(it.id) is not None
    assert 'first = "aaaaaaaa"' in ids.ids_path().read_text(encoding="utf-8")


def test_the_app_always_writes_first(home):
    it = two_ids(home)
    third = ids.add("三")
    for step in (
        lambda: ids.use(it.id),
        lambda: ids.remove(third.id),
        lambda: ids.use(ids.load_ids().first.id),
    ):
        step()
        text = ids.ids_path().read_text(encoding="utf-8")
        assert "\nfirst = " in text and not ids.load_ids().broken


# ---------------------------------------------------------------- 検-123 --folder の記録を current にしない（N1）


def test_switching_from_a_folder_window_keeps_the_current(home, tmp_path):
    it = two_ids(home)
    first = ids.load_ids().first.id
    ids.use(first)
    base_fields = base(home) / "fields.toml"
    fields_mod.remember_folder(home / "seed", base_fields)  # 普段の記録が current
    sample = tmp_path / "sample"
    app = make_app(str(sample))
    run(app.switch_id(it.id))
    fl = fields_mod.load_fields(base_fields)
    assert fl.get(fl.current).path == home / "seed"
    assert sample in [f.path for f in fl.fields]  # 一覧には足す（重なりの確かめが知る）
    assert ids.owner_of(sample).id == first
    run(app.switch_id(first))  # この窓で戻ると、この窓で開いていた記録
    assert app.project == sample
    other = make_app()  # フォルダーを指さずに開く窓は、普段の記録
    assert other.project == home / "seed"


# ---------------------------------------------------------------- 検-123 この窓の ID が外された後（N4）


def test_reloading_after_the_id_was_removed_opens_the_first(home):
    it = two_ids(home)
    app = make_app()
    assert app.ident == it.id
    gone = base(home) / "ids" / it.id / "credentials.toml"
    ids.remove(it.id)  # ほかの窓が外した
    app.open_folder(str(app.project))  # 畑を選ぶ、など
    first = ids.load_ids().first
    assert app.ident == first.id
    assert app.settings.credentials == base(home) / "credentials.toml"
    assert not gone.exists()
    with app.client() as c:
        assert c.invite == "token-katei"
    assert app.page.dialogs[-1].content.value == "この ID はほかの所で外されました。はじめの ID で開きます。"


def test_drawing_after_the_id_was_removed_opens_the_first(home):
    it = two_ids(home)
    app = make_app()
    ids.remove(it.id)
    app.refresh()
    assert app.ident == ids.load_ids().first.id
    assert app.project == home / "seed"
    badge = app.page.views[-1].appbar.actions[-1]
    assert badge.tooltip == "今の ID: はじめの ID（押すと替えられます）"
    assert not (base(home) / "ids" / it.id / "credentials.toml").exists()


def test_old_settings_never_recreate_a_removed_ids_secrets(home):
    it = two_ids(home)
    app = make_app()
    st = app.settings  # 送る途中などで持っていた設定
    ids.remove(it.id)
    gone = base(home) / "ids" / it.id / "credentials.toml"
    st.invite = "token-late"
    st.save()
    assert not gone.exists()
    assert hold_link.forget_token(app, "token-nakama", st) is False
    assert not gone.exists()
    assert settings_mod.load(it.path, credentials=gone).invite == ""
    assert not gone.exists()


def test_switching_from_a_removed_window_does_not_write_its_list(home, tmp_path):
    it = two_ids(home)
    loose = tmp_path / "loose"
    app = make_app(str(loose))
    assert app.ident == it.id
    ids.remove(it.id)
    first = ids.load_ids().first.id
    assert ids.claim(it.id, loose) is False
    run(app.switch_id(first))
    assert app.ident == first
    assert ids.owner_of(loose) is None
