# SPDX-License-Identifier: AGPL-3.0-or-later
"""外の AI に送る前の許し（設計書 §5.30 の 1）と、歯車のプライバシーの頁・本人の頁の入口（2、3）。

窓は FakePage に出た AlertDialog を押して答える。読む・話す・同定の本物は呼ばず、呼ばれたかだけを見る。
"""

from __future__ import annotations

import asyncio

import flet as ft
import pytest
from test_app import FakePage, observe, texts, walk
from test_photos import make_jpeg

from seed import cli, client, ids
from seed.app import consent, hold_link, settings_form, talk
from seed.app.main import App
from seed.app.strings import PRIVACY_URL, s
from seed.records import Observation

REAL_ANSWER = consent.answer_of  # conftest が許した事にする前の物（集める時に読む）
KEY = "sk-ant-" + "x" * 40
SERVER = "https://seed.test"
HOLD = "https://hold.test"
TITLE = s("ai_title", "ja")


@pytest.fixture(autouse=True)
def real_consent(monkeypatch):
    monkeypatch.setattr(consent, "answer_of", REAL_ANSWER)


@pytest.fixture(autouse=True)
def no_lookup(monkeypatch):
    from seed import lookup as L

    monkeypatch.setattr(L, "available", lambda: False)


@pytest.fixture(autouse=True)
def clean_hold():
    client._HOLD.clear()
    client._HOLD_MISS.clear()
    yield
    client._HOLD.clear()
    client._HOLD_MISS.clear()


@pytest.fixture
def reads(monkeypatch):
    """自分の鍵で読む（read_with_key）と、サーバーで読む（read_on_server）の作り物。呼ばれた ID の設定を溜める。"""
    got: list = []
    monkeypatch.setattr(talk, "read_with_key", lambda st, folder, obs: got.append(("key", st)))
    monkeypatch.setattr(talk, "read_on_server", lambda st, folder, obs, *a: got.append(("server", st)))
    return got


@pytest.fixture
def app(seedfolder, tmp_path):
    observe(seedfolder, tmp_path)
    a = App(FakePage(), str(seedfolder))
    a.lang = "ja"
    a.settings.anthropic_key = KEY
    return a


def latest(app) -> Observation:
    return Observation.read(app.folder.list_observations()[-1])


def windows(app) -> list[ft.AlertDialog]:
    return [
        d
        for d in app.page.dialogs
        if isinstance(d, ft.AlertDialog) and getattr(d.title, "value", "") == TITLE
    ]


def press(d: ft.AlertDialog, label: str) -> None:
    """窓のボタンを押す。押した後は窓が閉じ終わってから答える（走っている loop で、待たずに走らせる）。"""
    got = next(b for b in d.actions if b.content == label).on_click(None)
    if asyncio.iscoroutine(got):
        asyncio.ensure_future(got)


async def until(cond) -> None:
    for _ in range(400):
        if cond():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("not reached")


async def answer(app, coro, label: str | None):
    """coro を走らせ、許しの窓が出たら label を押す（None は窓が出ないはず）。coro の答えと出た窓を返す。"""
    before = len(windows(app))
    task = asyncio.ensure_future(coro)
    if label is None:
        got = await task
        assert len(windows(app)) == before
        return got, None
    await until(lambda: len(windows(app)) > before or task.done())
    assert len(windows(app)) > before, "the window did not open"
    d = windows(app)[-1]
    press(d, label)
    return await task, d


def said(app) -> list[str]:
    return [str(i.get("text") or "") for i in app.state.get("talk", [])]


# ---------------------------------------------------------------- 読む


def test_nothing_is_sent_before_the_answer_and_no_keeps_it_unsent(app, reads):
    async def go():
        task = asyncio.ensure_future(talk.read_obs(app, latest(app)))
        await until(lambda: windows(app))
        assert reads == []  # 窓が開いている間は送らない
        d = windows(app)[-1]
        shown = "\n".join(texts(d))
        assert "写真、写真の撮った場所、あなたの言葉" in shown
        assert "Anthropic の Claude（この端末から直に）" in shown
        press(d, "送らない")
        return await task

    assert asyncio.run(go()) is False
    assert reads == []
    assert s("ai_refused", "ja") in said(app)
    assert consent.stored(app.ident) == {consent.ANTHROPIC: consent.NO}
    # 覚えた「送らない」: 次は窓を出さずに、送らない一行だけ
    got, _ = asyncio.run(answer(app, talk.read_obs(app, latest(app)), None))
    assert got is False and reads == []


def test_yes_sends_and_is_asked_only_once(app, reads):
    got, _ = asyncio.run(answer(app, talk.read_obs(app, latest(app)), "送る"))
    assert got is True and [k for k, _ in reads] == ["key"]
    assert consent.stored(app.ident) == {consent.ANTHROPIC: consent.YES}
    assert not ids.consent_file(app.ident).read_text(encoding="utf-8").count(KEY)  # 秘密は書かない
    got, _ = asyncio.run(answer(app, talk.read_obs(app, latest(app)), None))
    assert got is True and len(reads) == 2


def test_answer_is_kept_out_of_the_secrets(app, reads, credentials_in_tmp):
    """答えは ID の置き場の consent.toml に。秘密の置き場（credentials.toml）には書かない。"""
    asyncio.run(answer(app, talk.read_obs(app, latest(app)), "送る"))
    assert ids.consent_file(app.ident).name == "consent.toml"
    assert "[send]" in ids.consent_file(app.ident).read_text(encoding="utf-8")
    secrets = credentials_in_tmp.read_text(encoding="utf-8") if credentials_in_tmp.exists() else ""
    assert "[send]" not in secrets


def test_closing_without_an_answer_sends_nothing_and_asks_again(app, reads):
    async def go():
        task = asyncio.ensure_future(talk.read_obs(app, latest(app)))
        await until(lambda: windows(app))
        app.page.pop_dialog()  # 戻るの印で閉じた
        return await task

    assert asyncio.run(go()) is False and reads == []
    assert consent.stored(app.ident) == {}
    assert s("ai_not_answered", "ja") in said(app)
    asyncio.run(answer(app, talk.read_obs(app, latest(app)), "送る"))
    assert len(reads) == 1


def test_a_new_destination_is_asked_again(app, reads, monkeypatch):
    """自分の鍵で許しても、招待のサーバーへは送り先を見せてもう一度聞く。家の PC はその言い方で。"""
    asyncio.run(answer(app, talk.read_obs(app, latest(app)), "送る"))
    app.settings.anthropic_key = ""
    app.settings.server_url = SERVER
    app.settings.invite = "invite-code-0001"
    got, d = asyncio.run(answer(app, talk.read_obs(app, latest(app)), "送る"))
    assert got is True and reads[-1][0] == "server"
    assert "Anthropic の Claude（招待のサーバー seed.test から）" in "\n".join(texts(d))
    monkeypatch.setattr(client, "is_home", lambda *a, **k: True)
    _, d = asyncio.run(answer(app, talk.read_obs(app, latest(app)), "送る"))
    assert "Anthropic の Claude（家の PC seed.test の Claude Code から）" in "\n".join(texts(d))
    assert set(consent.stored(app.ident)) == {consent.ANTHROPIC, f"server {SERVER}", f"home {SERVER}"}


def test_the_local_claude_code_on_the_pc_is_not_asked(app, reads, monkeypatch):
    from seed import local

    monkeypatch.setattr(local, "available", lambda: "/usr/bin/claude")
    monkeypatch.setattr(talk, "read_local", lambda st, folder, obs: reads.append(("local", st)))
    got, _ = asyncio.run(answer(app, talk.read_obs(app, latest(app)), None))
    assert got is True and reads[-1][0] == "local"


# ---------------------------------------------------------------- 話す


def test_words_are_not_sent_when_refused_and_are_kept_on_the_device(app, monkeypatch):
    sent: list = []
    monkeypatch.setattr(talk, "talk_direct", lambda *a, **k: sent.append(a))
    asyncio.run(answer(app, talk.send_words(app, "北の畝に麦を播いた"), "送らない"))
    assert sent == []
    assert "北の畝に麦を播いた" in [l.text for l in latest(app).record]
    line = said(app)[-1]
    assert line.startswith(s("ai_refused", "ja")) and s("ai_words_kept", "ja") in line


def test_words_are_sent_when_allowed(app, monkeypatch):
    sent: list = []

    async def fake(a, text, via):
        sent.append((text, via))

    monkeypatch.setattr(talk, "talk_direct", fake)
    asyncio.run(answer(app, talk.send_words(app, "畝の幅は"), "送る"))
    assert sent == [("畝の幅は", "key")]


# ---------------------------------------------------------------- 草の名（Pl@ntNet）


def test_plant_name_asks_with_its_own_destination(app, monkeypatch):
    monkeypatch.delenv("PLANTNET_API_KEY", raising=False)
    called: list = []
    monkeypatch.setattr(cli, "identify_photos", lambda *a, **k: called.append(a) or [])
    app.settings.server_url = SERVER
    app.settings.invite = "invite-code-0001"
    consent.remember(app.ident, consent.ANTHROPIC, consent.YES)  # Claude の許しは Pl@ntNet に使わない
    _, d = asyncio.run(answer(app, talk.name_latest(app), "送らない"))
    shown = "\n".join(texts(d))
    assert "写真（撮った場所は外します）" in shown and "Pl@ntNet（サーバー seed.test から）" in shown
    assert called == []
    asyncio.run(answer(app, talk.name_latest(app), None))  # 覚えた「送らない」
    assert called == []


# ---------------------------------------------------------------- 預かりだけの道


def test_hold_only_paths_never_open_the_window(app, reads, monkeypatch, tmp_path):
    app.settings.anthropic_key = ""
    app.settings.server_url = HOLD
    app.settings.invite = "app-token-from-hold-0001"
    client.mark_hold(HOLD)
    sent: list = []

    async def fake_send(a, name, rels):
        sent.append(rels)

    monkeypatch.setattr(hold_link, "send_observation", fake_send)
    got, _ = asyncio.run(answer(app, talk.read_obs(app, latest(app)), None))
    assert got is False and reads == []
    photo = make_jpeg(tmp_path / "in" / "c.jpg", taken="2026:11:06 09:00:00")
    asyncio.run(answer(app, talk.send_photos(app, [photo], "麦"), None))
    assert len(sent) == 1 and reads == []
    asyncio.run(answer(app, talk.send_words(app, "麦の芽"), None))
    assert windows(app) == []


# ---------------------------------------------------------------- ID ごと、競り合い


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


def two_ids(home, tmp_path):
    """はじめの ID（~/seed）と、足した ID（~/seed2）。どちらにも観察が一つ。窓ははじめの ID で開く。"""
    observe(home / "seed", tmp_path)
    second = ids.add("試し", home / "seed2", first_name="")
    observe(home / "seed2", tmp_path)
    first = ids.load_ids().first
    ids.use(first.id)
    a = App(FakePage(), str(home / "seed"))
    a.lang = "ja"
    a.settings.anthropic_key = KEY
    return a, first.id, second.id


def test_each_id_is_asked_on_its_own(home, tmp_path, reads):
    app, first, second = two_ids(home, tmp_path)
    assert app.ident == first
    asyncio.run(answer(app, talk.read_obs(app, latest(app)), "送る"))
    app.reopen(second)
    app.settings.anthropic_key = KEY
    got, d = asyncio.run(answer(app, talk.read_obs(app, latest(app)), "送らない"))
    assert d is not None and got is False and len(reads) == 1
    assert consent.stored(first) == {consent.ANTHROPIC: consent.YES}
    assert consent.stored(second) == {consent.ANTHROPIC: consent.NO}
    assert ids.consent_file(first) != ids.consent_file(second)


def test_switching_id_while_the_window_is_open_sends_nothing(home, tmp_path, reads):
    """窓を待つ間に ID を替えた: 替えた後に「送る」が押されても、どちらの ID の物も送らず、覚えない（検-121 と同じ類）。"""
    app, first, second = two_ids(home, tmp_path)

    async def go():
        task = asyncio.ensure_future(talk.read_obs(app, latest(app)))
        await until(lambda: windows(app))
        d = windows(app)[-1]
        app.reopen(second)  # 開き直した（窓は残った事にする）
        app.settings.anthropic_key = KEY
        press(d, "送る")
        return await task

    assert asyncio.run(go()) is False
    assert reads == []
    assert consent.stored(first) == {} and consent.stored(second) == {}
    assert said(app) == []  # 替えた先の話すには何も出さない


def test_switching_from_the_sheet_closes_the_window_and_sends_nothing(home, tmp_path, reads):
    app, first, second = two_ids(home, tmp_path)

    async def go():
        task = asyncio.ensure_future(talk.read_obs(app, latest(app)))
        await until(lambda: windows(app))
        await app.switch_id(second)  # 開き直す前に窓を閉じる
        return await task

    assert asyncio.run(go()) is False
    assert reads == [] and consent.stored(first) == {} and consent.stored(second) == {}


def test_removing_an_id_removes_its_answers(home, tmp_path, reads):
    _, _, second = two_ids(home, tmp_path)
    consent.remember(second, consent.ANTHROPIC, consent.YES)
    path = ids.consent_file(second)
    assert path.exists()
    ids.remove(second)
    assert not path.exists()
    assert not consent.remember(second, consent.ANTHROPIC, consent.YES)  # 外した ID の置き場には書かない
    assert not path.exists()


# ---------------------------------------------------------------- 歯車


class LaunchPage(FakePage):
    def __init__(self) -> None:
        super().__init__()
        self.launched: list[str] = []

    async def launch_url(self, url: str) -> None:
        self.launched.append(url)


def form(app) -> ft.AlertDialog:
    settings_form.open_form(app)
    return app.page.dialogs[-1]


def buttons(control) -> dict:
    return {c.content: c for c in walk(control) if isinstance(c, (ft.TextButton, ft.FilledButton))}


def test_revoking_in_the_gear_asks_again(app, reads):
    asyncio.run(answer(app, talk.read_obs(app, latest(app)), "送る"))
    d = form(app)
    shown = "\n".join(texts(d))
    assert "外の AI に送る" in shown and "Anthropic の Claude（この端末から直に）: 送ってよい" in shown
    buttons(d)["取り消す"].on_click(None)
    assert consent.stored(app.ident) == {}
    assert s("ai_none", "ja") in texts(d)  # 描き直した
    got, w = asyncio.run(answer(app, talk.read_obs(app, latest(app)), "送る"))
    assert w is not None and got is True


def test_gear_opens_the_privacy_page(seedfolder):
    app = App(LaunchPage(), str(seedfolder))
    app.lang = "ja"
    d = form(app)
    asyncio.run(buttons(d)["プライバシーの説明を開く"].on_click(None))
    assert app.page.launched == [PRIVACY_URL] == ["https://seed.aiseed.dev/privacy"]


def test_gear_shows_the_privacy_url_when_it_cannot_open(app, monkeypatch):
    async def cannot(a, url):
        return False

    monkeypatch.setattr(hold_link, "launch", cannot)
    d = form(app)
    asyncio.run(buttons(d)["プライバシーの説明を開く"].on_click(None))
    assert any(PRIVACY_URL in t for t in texts(d))
    assert any(PRIVACY_URL in t for t in said(app))


def test_no_own_page_entry_when_not_on_a_hold(seedfolder):
    app = App(LaunchPage(), str(seedfolder))
    app.lang = "ja"
    app.settings.server_url = SERVER
    assert "持ち出す・口座を消す" not in buttons(form(app))


def test_on_a_hold_the_gear_opens_its_me_page(seedfolder):
    app = App(LaunchPage(), str(seedfolder))
    app.lang = "ja"
    app.settings.server_url = HOLD
    client.mark_hold(HOLD)
    d = form(app)
    asyncio.run(buttons(d)["持ち出す・口座を消す"].on_click(None))
    assert app.page.launched == [f"{HOLD}/me"]


def test_a_plain_http_hold_me_page_is_not_opened(seedfolder):
    app = App(LaunchPage(), str(seedfolder))
    app.lang = "ja"
    app.settings.server_url = "http://hold.example"
    client.mark_hold("http://hold.example")
    d = form(app)
    asyncio.run(buttons(d)["持ち出す・口座を消す"].on_click(None))
    assert app.page.launched == []
    assert s("hold_me_not_https", "ja") in texts(d)


# ---------------------------------------------------------------- 窓が閉じ終わってから作り直す（Web で窓が残った）


def boards(app) -> list:
    """今、画面に見えている板と窓（一言の SnackBar は除く）。"""
    return [d for d in app.page.shown if not isinstance(d, ft.SnackBar)]


def watch_rebuilds(app) -> list[list]:
    """画面を作り直すたびに、その時に見えていた板と窓を溜める（閉じ終わる前に作り直すと、Web で窓が残る）。"""
    seen: list[list] = []
    real = app.refresh

    def refresh() -> None:
        seen.append(boards(app))
        real()

    app.refresh = refresh
    return seen


def rings(app) -> int:
    return sum(isinstance(c, ft.ProgressRing) for c in walk(talk.view(app)))


def test_no_closes_the_window_before_the_screen_is_rebuilt(app, monkeypatch):
    monkeypatch.setattr(talk, "talk_direct", lambda *a, **k: None)
    seen = watch_rebuilds(app)

    async def go():
        task = asyncio.ensure_future(talk.say_words(app, "北の畝に麦を播いた"))
        await until(lambda: windows(app))
        assert rings(app) == 0  # 答えを待つ間は「Claude が考えています…」を出さない
        d = windows(app)[-1]
        press(d, "送らない")
        await task
        return d

    d = asyncio.run(go())
    assert s("ai_refused", "ja") in said(app)[-1]
    assert boards(app) == [] and app.page.stuck == []
    assert len(seen) >= 2 and not any(d in b for b in seen)  # 答えの後の作り直しは、窓が閉じ終わってから
    assert rings(app) == 0  # 「送らない」の後も出さない


def test_yes_shows_the_thinking_ring_only_after_the_window_is_gone(app, monkeypatch):
    seen_rings: list = []

    async def fake(a, text, via):
        seen_rings.append((rings(a), boards(a)))

    monkeypatch.setattr(talk, "talk_direct", fake)
    seen = watch_rebuilds(app)

    async def go():
        task = asyncio.ensure_future(talk.say_words(app, "畝の幅は"))
        await until(lambda: windows(app))
        assert rings(app) == 0
        d = windows(app)[-1]
        press(d, "送る")
        await task
        return d

    d = asyncio.run(go())
    assert seen_rings == [(1, [])]  # 「送る」の後、窓が閉じ終わってから回る印
    assert boards(app) == [] and app.page.stuck == []
    assert len(seen) >= 2 and not any(d in b for b in seen)  # 作り直す時に、許しの窓は見えていない


def test_the_window_over_the_photo_closes_alone(app, monkeypatch):
    """写真の窓の上に出た許しの窓は、それだけを閉じ終える（写真の窓は残る）。"""
    from seed.app import gallery, photo

    monkeypatch.delenv("PLANTNET_API_KEY", raising=False)
    app.settings.server_url = SERVER
    app.settings.invite = "invite-code-0001"
    photo.open_viewer(app, gallery.all_shots(app), 0)
    viewer = app.page.dialogs[-1]

    async def go():
        task = asyncio.ensure_future(buttons(viewer)["この草の名前は？"].on_click(None))
        await until(lambda: windows(app))
        press(windows(app)[-1], "送らない")
        await task

    asyncio.run(go())
    assert boards(app) == [viewer] and app.page.stuck == []
    assert s("ai_not_sent_here", "ja") in texts(viewer)


def test_saving_the_gear_closes_it_before_the_screen_is_rebuilt(app):
    """歯車で保存すると、窓が閉じ終わってから作り直す（先に作り直すと Web で窓が残り、「閉じる」も効かなかった）。"""
    seen = watch_rebuilds(app)
    d = form(app)
    asyncio.run(buttons(d)["保存"].on_click(None))
    assert seen == [[]]
    assert boards(app) == [] and app.page.stuck == []
    assert isinstance(app.page.dialogs[-1], ft.SnackBar)  # 「設定を保存しました」
