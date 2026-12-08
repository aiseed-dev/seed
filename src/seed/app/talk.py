# SPDX-License-Identifier: AGPL-3.0-or-later
"""話す /。畑について Claude とやり取りする（Claude Code の画面のように、上から下へ、新しい物が下）。

作者 2026-11-06「Claude Code のようにチャット形式にすればいい」「Form 形式はすべてなくせ」
「記録と観察をできるだけ楽しくできるソフトでないとダメでしょう」「まちがいの指摘も基本はチャットでやる」。

やり取りは記録のファイルから組む。観察一件が一往復: 人の側は撮った写真と本人の言葉、Claude の側は今日の一枚、
見つけた事（読みの行）、問い、次の一枚。文字を打てる所は、一番下の一行だけ。

Claude を呼ぶ所（route。設定の札の一行で変えられる）は、PC が「手元の Claude Code → 自分の鍵 → サーバー」、
スマートフォンが「自分の鍵 → サーバー」の順で、在る物（設計書 §7.6）。

送った時の分かれ道（send）:
- 写真あり → 新しい観察にし、読む（Claude を呼ぶ所の通り）
- 言葉だけで、畑に入っていない写真（フォルダーか写真の名）と畑の名一つ → その畑に写して入れる（設計書 §5.17）
- 言葉だけ、手元の Claude Code → Claude Code に渡す（間違いの指摘、計画、公開などの細かい作業）
- 言葉だけ、自分の鍵かサーバー → 同じ事を、アプリの中の道具の繰り返しで（seed/direct.py）。公開は下書きまで。
  送るのは、下書きの全文を見せ、本人が「出す」を押した時
- 言葉だけ、どれも使えない（招待コードも鍵も無い、上限、止めている）→ 一番新しい観察に本人の言葉として足し、理由を返す
- サーバーが要るのに招待コードが無い → 「招待コードを貼ってください」。次の一行は招待コードとして保存し、やり取りに残さない
- 鍵を入れる（設定の札）→ 次の一行は鍵として保存し、やり取りにも記録にもログにも残さない
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import re
import string
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import flet as ft
import yaml

from seed import album, client, direct, land, local, loose, photos
from seed import handbook as HB
from seed import highlights as H
from seed import prompts as P
from seed.app import capture, cards, consent, hold_link, photo, theme
from seed.app.strings import error_text
from seed.app.strings import s as s_text_of
from seed.cli import package_skill, public_photos, read_local, read_on_server, read_with_key
from seed.client import ClientError
from seed.records import Folder, Line, Observation, Public, photo_rel

if TYPE_CHECKING:
    from seed.app.main import App

log = logging.getLogger("seed.app.talk")

FOUND_SHOWN = 3  # 見つけた事の、頭に見せる行の数（残りは「続きを読む」）
BIG_W = 560  # 今日の一枚の幅の上限


# ---------------------------------------------------------------- やり取りを記録から組む（Flet に依らない）


@dataclass
class Found:
    """見つけた事の一行と、その行が名で指す写真（相対の道）。"""

    line: Line
    photos: list[str] = field(default_factory=list)


@dataclass
class Turn:
    """観察一件 = 一往復。"""

    name: str  # 観察のファイル名の幹（日-時刻）
    obs: Observation
    words: list[str]  # 本人の言葉
    today: str | None  # 今日の一枚（相対の道）
    today_words: str
    found: list[Found]
    question: str | None
    answer: str | None  # 問いへの本人の答え
    next_shot: str | None

    @property
    def read(self) -> bool:
        return bool(self.obs.reading)


def turn_of(name: str, obs: Observation) -> Turn:
    pick, words = H.today(obs) if obs.photos or obs.reading else (None, "")
    if not obs.reading:
        words = ""
    found = [
        Found(l, H.photos_of(l.text, obs))
        for l in obs.reading
        if l.key != "tags" and not H.marked(l) and l.text.strip() != (words or "").strip()
    ]
    q = H.question(obs)
    return Turn(
        name=name,
        obs=obs,
        words=[l.text for l in obs.record if not H.marked(l)],
        today=pick,
        today_words=words,
        found=found,
        question=q,
        answer=H.answered(obs, q) if q else None,
        next_shot=H.next_shot(obs),
    )


def turns(folder: Folder) -> list[Turn]:
    """観察を古い順に一往復ずつ。読めないファイルは飛ばす。"""
    out = []
    for path in folder.list_observations():
        try:
            out.append(turn_of(path.stem, Observation.read(path)))
        except (ValueError, TypeError, OSError, yaml.YAMLError):
            continue
    return out


def changed_lines(before: list[Line], after: list[Line]) -> list[Line]:
    """読み直して変わった行（新しく出た文）。直した所として先に見せる。"""
    return [n for n in after if not any(o.same_statement(n) for o in before)]


def readings(folder: Folder) -> dict[str, list[Line]]:
    out = {}
    for path in folder.list_observations():
        try:
            out[path.stem] = list(Observation.read(path).reading)
        except (ValueError, TypeError, OSError, yaml.YAMLError):
            continue
    return out


# ---------------------------------------------------------------- やり取りに足す物（この窓の間だけ）
#
# state["talk"] の一件は dict: who（"me" / "claude"）、after（どの観察の後に出すか。無ければ頭）、
# text、fixed（直した行）、obs（どの観察の話か）、card（押した印の札）、fix（直し方のボタン。setup.fix_button）。
# 記録に残る物はファイルから組む。


def talk_state(app: App) -> list[dict]:
    return app.state.setdefault("talk", [])


def last_name(app: App) -> str | None:
    paths = app.folder.list_observations()
    return paths[-1].stem if paths else None


def add(app: App, **item) -> None:
    item.setdefault("after", last_name(app))
    talk_state(app).append(item)


def say(app: App, text: str, **kw) -> None:
    add(app, who="claude", text=text, **kw)


def say_error(app: App, ex: Exception, **kw) -> None:
    """読めなかった理由を一文で。命令を打つよう求める文（ログイン、部品）には、直すボタンを下に付ける（§5.19）。"""
    from seed.app import setup

    fix = setup.fix_of(app, getattr(ex, "word", None))
    say(app, error_text(ex, app.lang, **kw), **({"fix": fix} if fix else {}))


# ---------------------------------------------------------------- 送る


def routes(app: App) -> list[str]:
    """今使える、Claude を呼ぶ所（順に: 手元の Claude Code、自分の鍵、サーバー）。サーバーは招待コードが在れば。

    家の PC（home_url）が決まっていれば、サーバーはその PC で、その PC の招待コードが要る（設計書 §5.34 の 2）。
    """
    out = []
    if local.available() is not None:
        out.append("local")
    if app.settings.anthropic_key:
        out.append("key")
    if app.settings.reader_invite:
        out.append("server")
    return out


def route(app: App) -> str | None:
    """Claude を呼ぶ所。設定（seed.toml の read）が使えればそれ、無ければ使える物の先頭。どれも無ければ None。"""
    have = routes(app)
    if app.settings.read in have:
        return app.settings.read
    return have[0] if have else None


def read_via(app: App) -> str:
    """写真を読む所。どれも無ければサーバー（招待コードを頼む）。"""
    return route(app) or "server"


def can_talk_local(app: App) -> bool:
    return route(app) == "local"


def can_talk(app: App) -> bool:
    """言葉で頼む細かい作業ができるか（手元の Claude Code、自分の鍵、サーバーのどれか）。"""
    return route(app) is not None


def ask_invite(app: App, home: bool = False) -> None:
    """招待コードを頼む。home なら家の PC の 6 桁（次の一行は home_invite に入る。設計書 §5.34 の 2）。"""
    app.state["await_invite"] = True
    if home:
        app.state["invite_digits"] = True
        say(app, app.t("home_code_ask", url=app.settings.home_url))
        return
    say(app, app.t("talk_invite_ask"))


def ask_key(app: App) -> None:
    """自分の Claude の鍵を頼む。次に送られた一行を鍵として保存する。"""
    app.state.pop("await_invite", None)
    app.state["await_key"] = True
    say(app, app.t("talk_key_ask"))


async def take_key(app: App, key: str) -> None:
    """鍵を保存する（端末の中の秘密の置き場。credentials.toml）。その一行はやり取りにも記録にも残さない。"""
    app.state["await_key"] = False
    key = key.strip()
    if not key or any(c.isspace() for c in key) or len(key) < 20 or len(key) > 400:
        say(app, app.t("talk_key_bad_shape"))
        return
    app.settings.anthropic_key = key
    app.settings.save()
    app.state.pop("direct_messages", None)
    say(app, app.t("talk_key_set"))


def forget_key(app: App) -> None:
    app.settings.anthropic_key = ""
    app.settings.save()
    app.state.pop("direct_messages", None)
    say(app, app.t("talk_key_removed"))


async def read_obs(app: App, obs: Observation, sources: list[Path] | None = None) -> bool:
    """観察を読む（読み方は設定の通り）。読めたら True。招待コードが要れば頼む。

    サーバーの Claude を呼ぶのは、写真の読み取り（/api/read）と、言葉で頼む作業（/api/talk）。
    sources は撮った元の写真。家のサーバー（設計書 §5.13）にはそれを縮めずに送る。
    """
    via = read_via(app)
    if via == "server" and not app.settings.reader_invite:
        ask_invite(app, home=app.settings.to_home)
        return False
    # 預かりに読む口は無い（設計書 §5.27 の 24）。家の PC が決まっていれば読みはその PC へ（§5.34 の 2）
    if via == "server" and not app.settings.to_home and hold_link.on_hold(app):
        say(app, app.t("hold_no_read"))
        return False
    hb = HB.load(app.folder)
    if hb.problem:
        say(app, app.t("handbook_problem", why=hb.problem))
    if via == "server" and not hb.default:  # サーバーはサーバーの手引き（自然農法）で読む（設計書 §5.21）
        say(app, app.t("handbook_server", default=HB.DEFAULT.place_word(app.lang)))
    if not await consent.claude_ok(app, via):  # 外の AI に送る前の許し（設計書 §5.30 の 1）
        return False
    try:
        if via == "local":
            await asyncio.to_thread(read_local, app.settings, app.folder, obs)
        elif via == "key":
            await asyncio.to_thread(read_with_key, app.settings, app.folder, obs)
        else:
            extra = (sources,) if sources else ()  # 家のサーバーの時だけ撮った元を添える
            await asyncio.to_thread(read_on_server, app.settings, app.folder, obs, *extra)
    except (ClientError, photos.PhotoError) as ex:
        say_error(app, ex, server=app.settings.reader)
        return False
    obs.write(app.folder.observation_path(obs))
    return True


async def home_server(app: App) -> bool:
    """写真を家のサーバー（seed home。設計書 §5.13）に送るか。サーバーで読む時だけ聞く（URL ごとに一度）。

    預かり（設計書 §5.27）も True（カメラを出た時の動画は、預かりへも送る。client.video が塊で送る）。
    """
    if not app.settings.to_home and await hold_link.hold_server(app):
        return True
    if read_via(app) != "server" or not app.settings.reader_invite:
        return False
    if app.settings.to_home:  # 家の PC（home_url。設計書 §5.34 の 2）
        return True
    return await asyncio.to_thread(client.is_home, app.settings.server)


async def send_photos(app: App, paths: list[Path], text: str) -> bool:
    """写真を記録に取り込み、観察にして読む。取り込めたか（photos/ に写したか）を返す。"""
    # 預かりと覚えている人は、送れるか分からない時（網が無い、token が無い）も一覧に足して残す（検-110）
    # 家の PC が決まっていれば、写真はその PC へ（設計書 §5.34 の 2）
    if not app.settings.to_home and (hold_link.on_hold(app) or await hold_link.hold_server(app)):
        return await send_photos_hold(app, paths, text)
    # 家のサーバーへ送る時は、スマートフォンには読み用の小さな写しだけを残す（元は PC へ。seed.toml は変えない）
    home = await home_server(app)
    keep = "text" if home else app.settings.keep
    imported = False
    try:
        rel = await asyncio.to_thread(photos.import_photos, app.folder, paths, keep)
        imported = True
        obs = await asyncio.to_thread(photos.observation_for, app.folder, rel, app.lang)
    except photos.PhotoError as ex:
        say_error(app, ex)
        return imported
    except (OSError, TimeoutError) as ex:
        say(app, str(ex))
        return imported
    obs.kind = app.state.get("kind", "own")
    obs.ask = list(dict.fromkeys([*obs.ask, *LAND_ASKS]))  # 土と歴史はいつも聞く（流れの中で選ばせない）
    if text:
        obs.say("said", text.replace("\n", " "))
    obs.write(app.folder.observation_path(obs))
    app.state.pop("next_words", None)  # 新しい写真: 前の返事の一言は場面に合わなくなる
    if await read_obs(app, obs, list(paths) if home else None):
        app.state["just_read"] = app.folder.observation_path(obs).stem  # 読みが返った直後の例（§5.19）
    if obs.location and not app.folder.place_data():
        await place_data(app, quiet=True)  # 初めての位置の入った写真: 土地の成り立ちを調べておく（AI 無し）
    return True


async def send_photos_hold(app: App, paths: list[Path], text: str) -> bool:
    """預かり（設計書 §5.27 の 24、26）へ。記録に元のまま取り込み（端末の元は消さない）、観察にして送る。読みは呼ばない。

    読み用の小さな写し（keep の text）にはしない。預かりの答えの sha256 と比べるのは、この元。
    """
    from seed import keep as keep_mod

    keep = app.settings.keep if keep_mod.full_jpeg(app.settings.keep) else "photos"
    try:
        rel = await asyncio.to_thread(photos.import_photos, app.folder, paths, keep)
    except photos.PhotoError as ex:
        say_error(app, ex)
        return False
    except (OSError, TimeoutError) as ex:
        say(app, str(ex))
        return False
    try:
        obs = await asyncio.to_thread(photos.observation_for, app.folder, rel, app.lang)
    except (photos.PhotoError, OSError) as ex:
        say_error(app, ex)
        return True
    obs.kind = app.state.get("kind", "own")
    if text:
        obs.say("said", text.replace("\n", " "))
    obs.write(app.folder.observation_path(obs))
    app.state.pop("next_words", None)
    await hold_link.send_observation(app, app.folder.observation_path(obs).stem, rel)
    return True


async def send_words(app: App, text: str) -> None:
    """言葉だけ。Claude を呼ぶ所の通りに頼む（直す、計画、公開の下書きなどの細かい作業）。

    手元の Claude Code はそれに渡す。自分の鍵かサーバーは、アプリの中の道具の繰り返しで同じ事をする。
    どれも使えない（招待コードも鍵も無い、上限、止めている）時は、一番新しい観察に本人の言葉として足すだけにし、
    理由を返す。次に写真を送った時の読み取りが、前の観察の本人の言葉を「本人が直した事」として先に読む。
    """
    via = route(app)
    if via == "local":
        before = readings(app.folder)
        extra = {"fields": [f.root.name for f in app.fields]} if app.whole else {}  # 根で、畑の並びを添えて
        if getattr(
            app, "ident", ""
        ):  # 窓の ID の秘密と畑の一覧を子に渡す（ids.toml の今の ID ではない。検-120）
            extra["ident"] = app.ident
        try:
            reply, session = await asyncio.to_thread(
                local.talk, app.folder, text, app.lang, app.state.get("claude_session"), **extra
            )
        except ClientError as ex:
            say_error(app, ex)
            return
        app.state["claude_session"] = session
        add_reply(app, before, reply or app.t("talk_done"))
        return
    if via == "server" and not app.settings.to_home and await hold_link.hold_server(app):
        # 預かりに話す口（/api/talk）は無い。言葉は端末の記録に残し、Claude のアプリで話す案内を出す（§5.27 の 24）
        kept = note_words(app, text)
        say(app, (app.t("hold_words_kept") + "\n" if kept else "") + app.t("hold_talk"))
        return
    if via in ("key", "server"):
        # 外の AI に送る前の許し（設計書 §5.30 の 1）。送らない時は、言葉を一番新しい観察に残す
        def keep() -> bool:
            return last_name(app) is not None and note_words(app, text)

        if not await consent.claude_ok(app, via, keep):
            return
        # プロジェクト全体では、今は一つ目の畑で（talk_whole_pick の一文を入力の上に出す）
        await talk_direct(app.for_field(app.fields[0]) if app.whole else app, text, via)
        return
    if note_words(app, text):
        say(app, app.t("talk_noted") + app.t("talk_noted_how"))


def note_words(app: App, text: str) -> bool:
    """一番新しい観察に本人の言葉として足す（問いが残っていれば、その答えとして）。観察が無ければ False。"""
    name = last_name(app)
    if name is None:
        say(app, first_photo_text(app))
        return False
    path = app.folder.observations / f"{name}.md"
    obs = Observation.read(path)
    q = H.question(obs)
    line = H.answer_line(q, text, app.lang) if q and not H.answered(obs, q) else Line("said", text)
    obs.record.append(Line(line.key, line.text.replace("\n", " ")))
    obs.write(path)
    return True


def add_reply(app: App, before: dict[str, list[Line]], text: str, **kw) -> None:
    """Claude の返事。読み直して変わった行（直した所）を先に出す。

    返事の終わりの `>> ` の行（次の一言。設計書 §5.19）は、画面に出す前と残す前に外し、入力の上の例にだけ出す
    （app.state。記録に残さない。次の返事で入れ替わり、畑を替えれば消える）。
    """
    text, words = P.split_next_words(text)
    app.state["next_words"] = words
    after = readings(app.folder)
    fixed = [l for n, lines in after.items() if before.get(n) for l in changed_lines(before[n], lines)]
    add(app, who="claude", text=text or app.t("talk_done"), fixed=fixed, reply=True, **kw)


def drop_next_lines(messages: list[dict]) -> None:
    """自分の鍵とサーバーのやり取り（次の頼みでも送る物）からも、Claude の返事の `>> ` の行を外す。"""
    for m in messages:
        content = m.get("content")
        if m.get("role") != "assistant" or not isinstance(content, list):
            continue
        for b in content:
            if isinstance(b, dict) and b.get("type") == "text" and ">>" in str(b.get("text") or ""):
                b["text"] = P.split_next_words(str(b["text"]))[0] or "-"  # 空の文の塊は API が受けない


def transport(app: App, via: str):
    """Claude を呼ぶ運び方。自分の鍵は、手引き（本人のフォルダーの skill/、無ければ包みの物）を添えて。"""
    if via == "key":
        skill = app.folder.skill if (app.folder.skill / "SKILL.md").is_file() else package_skill()
        keys = HB.load(app.folder).keys  # 読みの key は本人の手引きの物（設計書 §5.21）
        return direct.KeyTransport(app.settings.anthropic_key, app.settings.model, skill, app.lang, keys)
    return direct.ServerTransport(app.settings, field=app.field_name or "")


STOP_WORDS = {
    "max_rounds": "talk_max_rounds",
    "stopped": "talk_stopped",
    "max_tokens": "talk_cut",
    "refusal": "talk_refused",
}


async def talk_direct(app: App, text: str, via: str) -> None:
    """自分の鍵かサーバーで、道具の繰り返し。待つ間も画面は動き、「止める」で次の一往復の前に止まる。"""
    messages: list[dict] = app.state.setdefault("direct_messages", [])
    desk = direct.Desk(app.folder, app.settings)
    stop = threading.Event()
    app.state["talk_stop"] = stop
    app.refresh()  # 待つ間の印に「止める」を出す
    before = readings(app.folder)
    try:
        out = await asyncio.to_thread(direct.run, transport(app, via), desk, messages, text, stop)
    except ClientError as ex:
        # 使えなかった: 本人の言葉は観察に残し、理由を人の言葉で
        reason = error_text(ex, app.lang, server=app.settings.reader)
        if last_name(app) is not None and note_words(app, text):
            reason += "\n" + app.t("talk_noted")
        say(app, reason)
        return
    finally:
        app.state.pop("talk_stop", None)
    drop_next_lines(messages)
    reply = out.text or app.t("talk_done")
    if out.stopped:
        reply = (out.text + "\n\n" if out.text else "") + app.t(STOP_WORDS[out.stopped])
    add_reply(app, before, reply)
    for rel in out.drafts:
        add_draft(app, rel)


def add_draft(app: App, rel: str) -> None:
    """公開の下書きを、全文と「出す」で出す。送るのは本人が押した時だけ。"""
    try:
        text = (app.folder.root / rel).read_text(encoding="utf-8")
    except OSError:
        say(app, app.t("talk_draft_missing"))
        return
    add(app, who="claude", draft=rel, draft_text=text)


def draft_photos(text: str) -> list[str]:
    """下書きの photo の行が指す写真（手元の相対の道）。読めない下書きなら空。"""
    try:
        pub = Public.parse(text)
    except (ValueError, TypeError, KeyError, yaml.YAMLError):
        return []
    return [r for r in (photo_rel(n) for n in pub.photo_names()) if r]


async def send_draft(app: App, item: dict) -> None:
    """「出す」を押した。見せた全文と今のファイルが同じ時だけ、その中身と、photo の行が指す写真を縮めて送る。

    行が指す写真が手元に無ければ送らず、その事を返す。
    """
    path = app.folder.root / item["draft"]
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        say(app, app.t("talk_draft_missing"))
        app.refresh()
        return
    if text != item.get("draft_text"):
        item["draft_text"] = text
        say(app, app.t("talk_draft_changed"))
        app.refresh()
        return
    try:
        pub = Public.parse(text)
        shots, missing = await asyncio.to_thread(public_photos, app.folder, pub)
    except (ValueError, TypeError, KeyError, OSError, yaml.YAMLError) as ex:
        say(app, error_text(ex, app.lang))
        app.refresh()
        return
    if missing:
        say(app, app.t("draft_photo_missing", names=", ".join(missing)))
        app.refresh()
        return
    try:
        got = await app.call("publish", text, *([shots] if shots else []))
    except ClientError as ex:
        say(app, error_text(ex, app.lang, server=app.settings.server))
        app.refresh()
        return
    item["sent"] = True
    try:  # 送った全文を覚える（public/.sent.json。サーバーが預かった時も）
        app.folder.mark_sent(Path(item["draft"]).stem, text)
    except OSError as ex:  # 送れてはいる。覚えられないと「下書きを見せて」にまた出るだけ
        log.warning("could not record the sent draft: %s", ex)
    app.index = None
    if got.get("state") == "pending":  # サーバーが預かった。動かす人が読んでから載る
        say(app, app.t("publish_pending"))
    else:
        say(app, app.t("published", url=got.get("url") or got.get("id")))
    app.refresh()


def ask_server(app: App) -> None:
    """サーバーの URL を頼む（家のサーバー、seed home。設計書 §5.13）。次に送られた一行を URL として保存する。"""
    app.state.pop("await_invite", None)
    app.state.pop("await_key", None)
    app.state["await_server"] = True
    say(app, app.t("talk_server_ask"))


async def take_server(app: App, text: str) -> None:
    """サーバーの URL を seed.toml の server_url に保存する。その一行はやり取りに残さない。"""
    url = text.strip()
    if not url.startswith(("http://", "https://")) or any(c.isspace() for c in url):
        say(app, app.t("server_url_bad"))  # 待ったまま。もう一度貼れる
        return
    url = url.rstrip("/")
    app.state["await_server"] = False
    if url != app.settings.server_url:
        app.settings.invite = ""  # 前のサーバーの token を新しい相手へ送らない（検-093）
    app.settings.server_url = url
    hold_link.forget_other(app)  # 前の URL の「預かり」の覚えを消す（検-110）
    app.settings.save()
    client.forget_home(url)
    app.state.pop("home_asked", None)  # 設定の札でもう一度聞く
    app.state.pop("direct_messages", None)
    say(app, app.t("server_url_set", url=url))


async def find_home(app: App) -> None:
    """同じ Wi-Fi の PC（seed home）を探す。見つかれば家の PC（home_url）に書き、6 桁の招待コードを待つ。

    外のサーバー（server_url、invite）と読む所には触らない（設計書 §5.34 の 2）。探す間に ID を替えた時は、
    替えた先の話すには何も出さず、設定にも書かない（押した ID で探し直せる。検-121）。
    """
    from seed.app import home_pc

    kind, url = await home_pc.find(app)
    if kind == "moved":
        return
    if kind == "none":
        say(app, app.t("home_not_found"))
        app.refresh()
        return
    app.state.pop("await_server", None)
    app.state.pop("await_key", None)
    app.state["await_invite"] = True
    app.state["invite_digits"] = True
    say(app, app.t("home_found", url=url))
    app.refresh()


async def take_invite(app: App, code: str) -> None:
    """招待コードを保存する。その一行はやり取りに残さない。まだ読めていない観察があれば読む。"""
    from seed.app import settings_form

    family = bool(app.state.get("invite_digits"))  # 家のサーバーの 6 桁を待っていた
    app.state["await_invite"] = False
    app.state.pop("invite_digits", None)
    typed = "".join(code.split())
    line = app.t("talk_invite_set")
    if family:  # 家の PC の 6 桁は home_invite へ（外のサーバーの招待コードには触らない。設計書 §5.34 の 2）
        from seed.app import home_pc

        home_pc.put_code(app, typed)
        say(app, line)
        app.page.run_task(home_pc.fetch, app)  # 畑の並びを聞いて覚える
        await read_unread(app)
        return
    if settings_form.wants_claim(app, "", typed):
        st = app.settings  # 替えを待つ間に ID を替えても、打った時の ID に token を置く（検-121）
        kind, got = await asyncio.to_thread(settings_form.claim_pickup, hold_link.Pinned(app, st), "", typed)
        if app.settings is not st:  # 替えた先の ID の物と画面には触らない
            if kind != "error":
                hold_link.fresh(app, st)  # その間に同じ置き場へ書かれた物を、古い st で消さない
                st.invite = got["token"] if kind == "ok" else typed
                hold_link.save_pinned(app, st)  # 戻った窓の設定にも置く（A → B → A。後の保存で消さない）
            return
        if kind == "error":  # 何も保存しない。もう一度打てる
            app.state["await_invite"] = True
            say_error(app, got, server=app.settings.server)
            app.refresh()
            return
        if kind == "ok":
            typed = got["token"]
            line = settings_form.pickup_line(app, got)
    app.settings.invite = typed
    app.settings.save()
    say(app, line)
    if hold_link.on_hold(
        app
    ):  # 預かりでは読まない（設計書 §5.27 の 24）。入り直しが通ったら一度送り直す（検-110）
        await hold_link.resend(app)
        app.refresh()
        return
    await read_unread(app)


async def read_unread(app: App) -> None:
    """一番新しい観察がまだ読めていなければ読む（招待コードを入れた後）。"""
    name = last_name(app)
    if name is None:
        return
    obs = Observation.read(app.folder.observations / f"{name}.md")
    if obs.reading or not obs.photos:
        return
    app.state["pending"] = {"text": "", "photos": []}
    app.refresh()
    try:
        await read_obs(app, obs)
    finally:
        app.state.pop("pending", None)
        app.refresh()


async def add_photos(app: App, text: str) -> None:
    """写真を足す: スマートフォンは撮る画面（画面の確かめ用のブラウザでも）、PC は写真を選ぶ。

    プロジェクト全体の時は、畑を選ぶ板を出す（写真は畑に入れる）。
    """
    if app.whole:
        app.show_projects()
        return
    if capture.available(app.page):
        app.state["capture"] = capture.Session()
        app.state["capture_text"] = text
        app.refresh()
        return
    try:
        paths = await app.pick_photos()
    except (OSError, TimeoutError) as ex:
        say(app, str(ex))
        app.refresh()
        return
    if paths:
        await add_picked(app, text, paths)


async def add_library(app: App, text: str) -> None:
    """スマートフォンの写真ライブラリーから選んで入れる（capture.library_available の時。撮るの横の印）。

    入れ方は PC で選んだ時と同じ（add_picked）。選んだ写真の場所は写真の EXIF の物だけを使い、今いる所は使わない。
    """
    if app.whole:
        app.show_projects()
        return
    try:
        paths = await app.pick_library()
    except Exception as ex:  # noqa: BLE001  選び手が開けない（端末の誤り）を一行で見せる
        say(app, str(ex) or type(ex).__name__)
        app.refresh()
        return
    try:
        if paths:
            await add_picked(app, text, paths, library=True)
    finally:
        await asyncio.to_thread(drop_picked, paths)


def drop_picked(paths: list[Path]) -> None:
    """写真ライブラリーから選んだ物の写し（端末の一時の場所 seed-pick/）を、入れ終わった後に消す。

    元は写真ライブラリーに在る。前に落ちて残った古い写しも、同じ所から消す（bundle.clean_leftovers）。
    """
    from seed import bundle

    for p in paths:
        p.unlink(missing_ok=True)
    for d in {p.parent for p in paths}:
        if d.name == "seed-pick":
            bundle.clean_leftovers(d, "*")


async def add_picked(app: App, text: str, paths: list[Path], library: bool = False) -> None:
    """選んだ写真・動画・zip を入れる。動画は videos/ に置き、写真は日ごとに 6 枚ずつの観察にして順に読む。

    zip は記録のフォルダーの中の一時の場所に取り出し、終われば消す（作者 11-07「zipでまとめていれたいので」）。
    library はスマートフォンの写真ライブラリーから選んだ時。撮った場所の無い写真の数を一行で言い、動画は撮る画面で
    撮った物と同じに家のサーバーへ送る。HEIC は拡張が JPEG に直して渡すが、直せなかった物が来た時のために、
    HEIC を開く部品（pillow-heif）の無いスマートフォンでは、ほかの写真を止めないよう先に外して一行で言う。
    """
    import shutil
    import tempfile

    from seed import bundle

    app.folder.root.mkdir(parents=True, exist_ok=True)
    bundle.clean_leftovers(app.folder.root, ".unzip-*")  # 前に落ちた時の残り
    tmp = Path(tempfile.mkdtemp(prefix=".unzip-", dir=app.folder.root))
    try:
        try:
            picked = await asyncio.to_thread(bundle.unpack, paths, tmp)
            heic: list[Path] = []
            if library and not photos.heic_ready():
                heic = [p for p in picked.photos if p.suffix.lower() in photos.HEIC_SUFFIXES]
                picked.photos = [p for p in picked.photos if p not in heic]
            nowhere = await asyncio.to_thread(bundle.without_location, picked.photos) if library else []
            placed = []
            for v in picked.videos:
                # zip から出した物と、写真ライブラリーの写し（端末の一時の場所）は動かす。PC で選んだ元は写す
                move = library or v.is_relative_to(tmp)
                placed.append(await asyncio.to_thread(bundle.place_video, app.folder.root, v, move))
            groups = await asyncio.to_thread(bundle.photo_groups, picked.photos)
        except Exception as ex:  # noqa: BLE001  壊れた zip、大きすぎる、円盤が一杯、を本人に見せる
            say(app, app.t("bundle_bad", why=str(ex) or type(ex).__name__))
            app.refresh()
            return
        if placed:
            rel = [p.relative_to(app.folder.root).as_posix() for p in placed]
            where = ", ".join(rel[:3]) + (" …" if len(rel) > 3 else "")
            say(app, app.t("bundle_videos", n=len(placed), where=where))
        if picked.skipped:
            names = ", ".join(picked.skipped[:5]) + (" …" if len(picked.skipped) > 5 else "")
            say(app, app.t("bundle_skipped", n=len(picked.skipped), names=names))
        if heic:
            say(app, app.t("library_heic", n=len(heic)))
        if nowhere:
            say(app, app.t("library_no_location", n=len(nowhere)))
        if len(groups) > 1:
            say(app, app.t("bundle_groups", photos=len(picked.photos), n=len(groups)))
        if not groups and not placed and not heic:
            say(app, app.t("bundle_nothing"))
        if library and placed:
            app.page.run_task(capture.send_pending_videos, app)  # 撮った動画と同じに、PC へ
        app.refresh()
        for i, g in enumerate(groups):
            await send(app, text if i == 0 else "", g)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    await tell_loose(app)  # 入れた後に、畑に入っていない写真をもう一度探す（設計書 §5.17）


# ---------------------------------------------------------------- 畑に入っていない写真（設計書 §5.17）
#
# プロジェクトの根から seed が見ない所の写真を探し（seed/loose.py）、話すの中で知らせる。操作の画面は作らず、
# 本人の言葉（「島根のは知人の田」）で入れる先を聞く。消すのは本人で、アプリは消す命令を見せるだけ。

LOOSE_SHOWN = 20  # 一度に道と小さな絵を出す数（残りは数だけ）
LOOSE_DIRS_SHOWN = 10  # もう入っている写真の在るフォルダーを名で出す数


def loose_fields(app: App) -> list[str]:
    """入れる先の畑の名（loose.field_dirs と同じ。fields/ の無いプロジェクトは根のフォルダーの名）。"""
    return [f.root.name for f in app.fields] or [app.project.name]


def _kanji(c: str) -> bool:
    """仮名と漢字（名の前後に空きを入れるかを決める）。"""
    return "\u3040" <= c <= "\u30ff" or "\u3400" <= c <= "\u9fff" or c == "\u3005"


def loose_t(app: App, word: str, **kw) -> str:
    """名（畑やフォルダー）を差し込む文。日本語は、仮名・漢字と英数字が接する所にだけ空きを入れる。

    「1 枚を知人の田に入れます」「1 枚を rokuse に入れます」「「北側の畑のは rokuse」」。
    """
    template = s_text_of(word, app.lang)
    if app.lang != "ja":
        return template.format(**kw)
    out, pad_next = "", False
    for literal, name, spec, conv in string.Formatter().parse(template):
        if pad_next and literal and _kanji(literal[0]):
            out += " "
        out += literal
        pad_next = False
        if name is None:
            continue
        value = format(kw[name], spec or "")
        if value and out and _kanji(out[-1]) and value[0].isascii() and value[0].isalnum():
            out += " "
        out += value
        pad_next = bool(value) and value[-1].isascii() and value[-1].isalnum()
    return out


def loose_text(app: App, groups: list[loose.Group]) -> str:
    items = loose.loose_items(groups)
    lines = [app.t("loose_head", n=len(items))]
    for it in items[:LOOSE_SHOWN]:
        if it.metres is None:
            lines.append(app.t("loose_nowhere", path=it.rel))
        else:
            lines.append(loose_t(app, "loose_near", path=it.rel, field=it.field, m=it.metres))
    if len(items) > LOOSE_SHOWN:
        lines.append(app.t("loose_more", n=len(items) - LOOSE_SHOWN))
    # もう入っている写真の在るフォルダーは、名で（全部か、何枚のうち何枚か）。撮った時刻だけが同じ写真は、
    # 「たぶん入っている」として分けて言う（中身が同じとは確かめていない。検-048）
    known = [g for g in groups if g.all_in or g.some_in]
    for g in known[:LOOSE_DIRS_SHOWN]:
        n_in = len(g.items) - len(g.loose) - len(g.maybe)
        if g.all_in and not g.maybe:
            lines.append(app.t("loose_dir_all", folder=g.folder))
        elif n_in:
            lines.append(app.t("loose_dir_some", folder=g.folder, total=len(g.items), n=n_in))
        if g.maybe:
            lines.append(app.t("loose_dir_maybe", folder=g.folder, n=len(g.maybe)))
    if len(known) > LOOSE_DIRS_SHOWN:
        lines.append(app.t("loose_more_dirs", n=len(known) - LOOSE_DIRS_SHOWN))
    first = items[0]
    group = next(g for g in groups if first in g.items)
    name = group.name or Path(first.rel).stem
    lines.append(loose_t(app, "loose_hint", name=name, field=first.field or loose_fields(app)[0]))
    return "\n".join(lines)


async def tell_loose(app: App) -> None:
    """畑に入っていない写真を探し、在れば Claude の側に一言。同じ顔ぶれは二度言わない（state["loose_told"]）。"""
    try:
        groups = await asyncio.to_thread(loose.scan, app.project, app.settings.bulk or None)
    except OSError:
        return
    app.state["loose"] = groups
    items = loose.loose_items(groups)
    told = frozenset(i.rel for i in items)
    if told == app.state.get("loose_told"):
        return
    app.state["loose_told"] = told
    if not items:
        return
    say(app, loose_text(app, groups), loose=[str(i.path) for i in items[:LOOSE_SHOWN]])
    app.refresh()


async def place_loose(app: App, text: str) -> bool:
    """本人の言葉が入っていない写真と畑一つを指していれば、その畑に入れる（写して入れ、元は残す）。違えば False。"""
    groups = app.state.get("loose") or []
    got = loose.match(text, groups, loose_fields(app)) if groups else None
    if got is None:
        return False
    paths, name = got
    into = next((f for f in app.fields if f.root.name == name), None)
    target = app if into is None or into.root == app.folder.root else app.for_field(into)
    add(app, who="me", text=text)
    names = ", ".join(p.name for p in paths[:5]) + (" …" if len(paths) > 5 else "")
    say(app, loose_t(app, "loose_placing", n=len(paths), field=name, names=names))
    app.refresh()
    try:
        await add_picked(target, "", paths)
    except Exception as ex:  # 読みや照会が途中で落ちても、入った写真と消す命令までは見せる
        log.exception("畑に入っていない写真を入れる途中で落ちた")
        say(app, str(ex) or type(ex).__name__)
    if target is not app and not app.whole:  # 開いている畑と違う畑に入れた。読みはその畑に
        say(app, loose_t(app, "loose_elsewhere", field=name))
    try:  # add_picked の終わりの探し直しに頼らず、ここで探し直す（落ちた時も消す命令を決められるように）
        app.state["loose"] = await asyncio.to_thread(loose.scan, app.project, app.settings.bulk or None)
    except OSError:
        log.exception("畑に入っていない写真を探し直せない")
    touched = {p.parent for p in paths}
    gone = [p for p in loose.removable(app.state.get("loose") or []) if p in touched]
    if gone:
        say(app, app.t("loose_remove"), commands=[loose.rm_command(p) for p in gone])
    if any(g.path in touched and g.all_in and g.maybe for g in app.state.get("loose") or []):
        say(app, app.t("loose_maybe_kept"))  # 消す命令を出さない訳（時刻だけが同じ写真が残っている）
    app.refresh()
    return True


async def send(app: App, text: str, paths: list[Path] | None = None, as_example: bool = True) -> bool | None:
    """一番下の入力から送った物。待つ間は app.state["pending"] に置き、画面は読める。

    写真を送った時は、記録に取り込めたかを返す（send_photos）。言葉だけの時は None。"""
    text = (text or "").strip()
    paths = list(paths or [])
    if not text and not paths:
        return
    if app.state.get("await_key") and text and not paths:
        await take_key(app, text)
        return
    if app.state.get("await_server") and text and not paths:
        await take_server(app, text)
        return
    if app.state.get("await_invite") and text and not paths:
        await take_invite(app, text)
        return
    answer_to = app.state.pop("answer_to", None)
    if answer_to and text and not paths and keep_answer(app, answer_to, text):
        app.refresh()
        return
    if not paths:
        app.state.pop("just_read", None)  # 読みが返った直後の例は、次に言葉を送るまで
    to = app.state.pop("talk_to", None)
    if to and text and not paths:
        await cards.send_word(app, to, text)
        return
    if not paths and await place_loose(app, text):
        return
    if as_example and not paths:
        key = example_of(app, text)
        if key is not None:
            await run_example(app, key)
            return
    if not paths:
        await say_words(app, text)
        return
    app.state["pending"] = {"text": text, "photos": paths}
    app.refresh()
    try:
        return await send_photos(app, paths, text)  # 写真を取り込めたか（end_capture が見る）
    finally:
        app.state.pop("pending", None)
        app.refresh()


async def say_words(app: App, text: str) -> None:
    """言葉を本人の言葉として下に出し、Claude を呼ぶ所の通りに頼む。例（Claude の付けた一言も）を押した時もここ。

    入力欄の待ち（鍵、招待コード、サーバーの URL、一言の宛先）は通さない: 例の言葉が鍵や宛先の一言にならないように。
    """
    add(app, who="me", text=text)  # 言葉はすぐ下に出す（待つ間も読める）
    app.state["pending"] = {"text": "", "photos": []}
    app.refresh()
    try:
        await send_words(app, text)
    finally:
        app.state.pop("pending", None)
        app.refresh()


# ---------------------------------------------------------------- 見た目


def width(app: App) -> float:
    return theme.fit_width(getattr(app.page, "width", None)) - 32


def me_bubble(app: App, controls: list[ft.Control]) -> ft.Control:
    return ft.Row(
        [
            ft.Container(
                # 吹き出しは右に寄せ、中は左揃えに一つ（短い行と折り返した行で揃えが混ざらない）
                ft.Column(controls, spacing=8, tight=True, horizontal_alignment=ft.CrossAxisAlignment.START),
                bgcolor=ft.Colors.PRIMARY_CONTAINER,
                padding=12,
                border_radius=16,
            )
        ],
        alignment=ft.MainAxisAlignment.END,
        wrap=True,
    )


def claude_side(controls: list[ft.Control]) -> ft.Control:
    return ft.Container(ft.Column(controls, spacing=10, tight=True), padding=ft.Padding.only(right=24))


def words_text(text: str) -> ft.Text:
    return ft.Text(text, size=theme.BODY_SIZE, selectable=True)


def verdict_mark(app: App, line: Line) -> ft.Control | None:
    if not line.verdict:
        return None
    word = app.t("right") if line.verdict == "right" else app.t("wrong")
    return theme.muted(f"→ {word}" + (f"（{line.reason}）" if line.reason else ""))


def found_row(app: App, turn: Turn, f: Found) -> ft.Control:
    shots = photo.shots_of(turn.obs)
    pics = []
    for rel in f.photos[:2]:
        i = turn.obs.photos.index(rel)
        t = photo.tile(app, shots, i, photo.TINY / 1.5)
        if t is not None:
            pics.append(t)
    body: list[ft.Control] = [words_text(f.line.text)]
    mark = verdict_mark(app, f.line)
    if mark is not None:
        body.append(mark)
    return ft.Row(
        [*pics, ft.Column(body, spacing=2, expand=True)],
        vertical_alignment=ft.CrossAxisAlignment.START,
        spacing=10,
    )


def question_card(app: App, text: str, answer: str | None) -> ft.Control:
    rows: list[ft.Control] = [
        ft.Row(
            [
                ft.Icon(ft.Icons.HELP_OUTLINE, color=ft.Colors.ON_TERTIARY_CONTAINER),
                theme.subheading(app.t("talk_question")),
            ],
            spacing=8,
        ),
        ft.Text(text, size=theme.BODY_SIZE, color=ft.Colors.ON_TERTIARY_CONTAINER, selectable=True),
    ]
    if answer:
        rows.append(theme.muted(app.t("talk_answered", answer=answer)))
    return ft.Container(
        ft.Column(rows, spacing=6, tight=True),
        bgcolor=ft.Colors.TERTIARY_CONTAINER,
        padding=14,
        border_radius=16,
    )


def next_card(app: App, text: str) -> ft.Control:
    return ft.Container(
        ft.Row(
            [
                ft.Icon(ft.Icons.PHOTO_CAMERA_OUTLINED, color=ft.Colors.PRIMARY),
                ft.Column(
                    [theme.muted(app.t("talk_next_shot")), words_text(text)],
                    spacing=2,
                    tight=True,
                    expand=True,
                ),
            ],
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
        padding=12,
        border_radius=16,
    )


def turn_controls(app: App, turn: Turn, hide: set[str]) -> list[ft.Control]:
    """一往復。hide は、この窓で送った言葉（下に別に出ている物）。"""
    t = app.t
    out: list[ft.Control] = []
    me: list[ft.Control] = []
    if turn.obs.photos:
        me.append(photo.strip(app, photo.shots_of(turn.obs), photo.SMALL * 0.75))
    for w in turn.words:
        if w not in hide:
            me.append(words_text(w))
    when = f"{turn.obs.date} {turn.obs.time[:5]}"
    me.append(theme.muted(f"{when} · {t('candidate')}" if turn.obs.kind == "candidate" else when))
    out.append(me_bubble(app, me))
    if not turn.read:
        return out
    side: list[ft.Control] = []
    if turn.today:
        shots = photo.shots_of(turn.obs)
        i = turn.obs.photos.index(turn.today)
        w = min(BIG_W, width(app) - 24)

        def open_big(e, shots=shots, i=i) -> None:
            photo.open_viewer(app, shots, i)

        pic = photo.picture(app, app.folder.root / turn.today, photo.BIG, w, w * 1.2, on_click=open_big)
        if pic is not None:
            side.append(pic)
    if turn.today_words:
        side.append(ft.Text(turn.today_words, size=18, weight=ft.FontWeight.W_500, selectable=True))
    opened: set[str] = app.state.setdefault("talk_open", set())
    seen = [f for f in turn.found if not is_land_line(f)]
    about = [f for f in turn.found if is_land_line(f)]
    shown = seen if turn.name in opened else seen[:FOUND_SHOWN]
    side += [found_row(app, turn, f) for f in shown]
    if len(seen) > len(shown):

        def more(e, name=turn.name) -> None:
            opened.add(name)
            app.refresh()

        side.append(ft.TextButton(t("talk_more", n=len(seen) - len(shown)), on_click=more))
    if about:  # 土や歴史に触れた行は、写真の行に埋もれないように分けて
        side.append(theme.muted(t("land_from_data")))
        side += [found_row(app, turn, f) for f in about]
    if turn.question:
        side.append(question_card(app, turn.question, turn.answer))
    if turn.next_shot:
        side.append(next_card(app, turn.next_shot))
    out.append(claude_side(side))
    return out


def item_controls(app: App, item: dict) -> list[ft.Control]:
    if item.get("card"):
        return [claude_side([cards.card(app, item["card"])])]
    if item["who"] == "me":
        return [me_bubble(app, [words_text(item["text"])])]
    side: list[ft.Control] = []
    fixed: list[Line] = item.get("fixed") or []
    if fixed:  # 直した行を先に
        side.append(theme.subheading(app.t("talk_fixed")))
        for l in fixed:
            row = ft.Row(
                [ft.Icon(ft.Icons.EDIT_NOTE, size=18), ft.Container(words_text(l.text), expand=True)],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.START,
            )
            side.append(row)
    if item.get("text"):
        side += reply_controls(app, item["text"]) if item.get("reply") else [words_text(item["text"])]
    if item.get("photos"):
        side.append(photos_strip(app, item["photos"], photo_index(app.folder), photo.SMALL))
    if item.get("places"):
        side += places_controls(app)
    if item.get("loose"):  # 畑に入っていない写真の小さな絵（HEIC も photo.load が縮める）
        pics = [photo.picture(app, Path(p), photo.TINY, photo.TINY, photo.TINY) for p in item["loose"]]
        side.append(ft.Row([p for p in pics if p is not None], wrap=True, spacing=8, run_spacing=8))
    if item.get("fix"):  # 命令を打つよう求めた文の下に、押して済むボタン（文の中の命令は残す）
        from seed.app import setup

        side.append(setup.fix_button(app, item["fix"]))
    for cmd in item.get("commands") or []:  # 写せる文字で（消すのは本人）
        side.append(theme.mono(cmd))
    if item.get("examples"):
        side.append(example_chips(app, item["examples"]))
    if item.get("draft"):
        side += draft_controls(app, item)
    if item.get("prune"):
        side += prune_controls(app, item)
    if item.get("keep_levels"):
        side.append(keep_controls(app))
    return [claude_side(side)]


def draft_controls(app: App, item: dict) -> list[ft.Control]:
    """公開の下書きの全文と「出す」。押すまでは送らない。"""

    async def go(e) -> None:
        if not app.state.get("pending") and not item.get("sent"):
            await send_draft(app, item)

    out: list[ft.Control] = [theme.muted(app.t("talk_draft", path=item["draft"]))]
    rels = draft_photos(item.get("draft_text") or "")
    if rels:  # 出て行く写真を、全文の上に
        out.append(photos_strip(app, rels, photo_index(app.folder), photo.SMALL))
    return [
        *out,
        ft.Container(
            theme.mono(item.get("draft_text") or ""),
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            padding=12,
            border_radius=12,
        ),
        ft.FilledButton(
            app.t("talk_draft_send"), icon=ft.Icons.PUBLISH, on_click=go, disabled=bool(item.get("sent"))
        ),
    ]


def pending_controls(app: App, pending: dict) -> list[ft.Control]:
    out: list[ft.Control] = []
    me: list[ft.Control] = []
    w = min(BIG_W, width(app) - 40)
    for p in pending.get("photos") or []:
        pic = photo.picture(app, Path(p), photo.BIG, w, w)
        if pic is not None:
            me.append(pic)
    if pending.get("text"):
        me.append(words_text(pending["text"]))
    if me:
        out.append(me_bubble(app, me))
    if pending.get("asking"):  # 外の AI に送ってよいかを窓で聞いている間は、回る印を出さない（consent.ask）
        return out
    word = pending.get("word") or ("talk_reading" if pending.get("photos") else "talk_thinking")
    row: list[ft.Control] = [ft.ProgressRing(width=18, height=18, stroke_width=2), theme.muted(app.t(word))]
    stop = app.state.get("talk_stop")
    if stop is not None:

        def halt(e) -> None:
            stop.set()

        row.append(ft.TextButton(app.t("talk_stop"), icon=ft.Icons.STOP_CIRCLE_OUTLINED, on_click=halt))
    out.append(claude_side([ft.Row(row, wrap=True)]))
    return out


def conversation(app: App) -> list[ft.Control]:
    """やり取りの全部（古い順）。"""
    t = app.t
    items = talk_state(app)
    hide = {i["text"] for i in items if i.get("who") == "me" and i.get("text")}
    out: list[ft.Control] = []
    if app.whole:
        return whole_conversation(app, items, hide)
    all_turns = turns(app.folder)
    if not all_turns:
        out.append(claude_side([words_text(t("talk_hello")), words_text(first_photo_text(app))]))
    names = {turn.name for turn in all_turns}
    for it in items:
        if it.get("after") is None or (not all_turns):
            out += item_controls(app, it)
    month = None
    for n, turn in enumerate(all_turns):
        month = add_month(out, turn, month)
        out += turn_controls(app, turn, hide)
        last = n == len(all_turns) - 1
        for it in items:
            after = it.get("after")
            # ほかの畑の観察の後に足した物（畑に入っていない写真を別の畑に入れた時）は、最後に
            if after == turn.name or (last and after is not None and after not in names):
                out += item_controls(app, it)
    pending = app.state.get("pending")
    if pending:
        out += pending_controls(app, pending)
    return out


def month_mark(month: str) -> ft.Control:
    """月が替わる所の細い印（YYYY-MM）。真ん中に小さく。"""
    text = theme.muted(month)
    text.size = 12
    return ft.Row([text], alignment=ft.MainAxisAlignment.CENTER)


def add_month(out: list[ft.Control], turn: Turn, month: str | None) -> str | None:
    """月が替わったら、その月の一つ目のやり取りの前に月の印を足し、今の月を返す（古い順。作者 11-07「畑ごと月ごとに」）。

    一つ目のやり取りの前には出さない（やり取りに日付があるので、替わり目だけ）。
    """
    now = (turn.obs.date or "")[:7] or None
    if now and month and now != month:
        out.append(month_mark(now))
    return now or month


def whole_conversation(app: App, items: list[dict], hide: set[str]) -> list[ft.Control]:
    """プロジェクト全体: 畑ごとの見出しとその畑のやり取り、その後にこの窓で話した物（設計書 §5.12）。"""
    out: list[ft.Control] = []
    for name, f in app.whole_parts():  # 畑ごと、その後に根に在る記録（§5.34 の 3）
        fa = app.for_field(f)
        field_turns = turns(f)
        if not field_turns:
            continue
        out.append(theme.subheading(name))
        month = None
        for turn in field_turns:
            month = add_month(out, turn, month)
            out += turn_controls(fa, turn, hide)
    if not out:
        out.append(claude_side([words_text(app.t("talk_hello")), words_text(first_photo_text(app))]))
    for it in items:
        out += item_controls(app, it)
    pending = app.state.get("pending")
    if pending:
        out += pending_controls(app, pending)
    return out


# ---------------------------------------------------------------- 「こういう事ができます」の例
#
# 入力の上に、人が言いそうな言葉で例を出す。押すとその言葉を送った物として扱い、答えを下に出す。
# AI 無しでアプリが答えられる物は、どの端末でもその場で。Claude が要る物は、使えない端末ではやり方を一言添えて返す。
# 並べ方（設計書 §5.19）: 場面の物（コードで選ぶ。AI を呼ばない）、Claude が返事の終わりに付けた次の一言、
# 今までの並び、の順に詰めて三つまで。最後に「ほかに何ができますか」をいつも置く。


@dataclass(frozen=True)
class Example:
    key: str
    needs_claude: bool = False  # Claude が要る（手元の Claude Code、自分の鍵、サーバーのどれか）


EXAMPLES = {
    e.key: e
    for e in (
        Example("first"),
        Example("by_place"),
        Example("landform"),
        Example("soil_q"),
        Example("past"),
        Example("track", needs_claude=True),
        Example("name_it"),
        Example("wrong"),
        Example("plan_make", needs_claude=True),
        Example("plan_show"),
        Example("publish", needs_claude=True),
        Example("published"),
        Example("others"),
        Example("plants"),
        Example("settings"),
        # 場面から選ぶ物
        Example("setup"),
        Example("find_pc"),
        Example("answer"),
        Example("today_shot"),
        Example("compare"),  # Claude が無ければ、場所ごとに時の順に並べる（AI 無し）
        Example("show_draft"),
        # 命令でしかできなかった、AI の要らない物（「ほかに何ができますか」に足す）
        Example("ledger"),
        Example("lots"),
        Example("weather"),
        Example("marks"),
        Example("keep"),
        Example("prune"),
        Example("more"),
    )
}
EXAMPLES_SHOWN = 3  # 一度に出す数（と「ほかに何ができますか」）
GAP_DAYS = 7  # 前の観察からこの日数が空いたら「今日の一枚」と「前と比べて」（設計書に日数は無い。一週間）
SAY = "say:"  # Claude の付けた一言の鍵の頭。鍵が無いので、文そのものを本人の言葉として送る
TOOLS = ("ledger", "lots", "weather", "marks", "keep", "prune")
NOT_TYPED = ("first", "today_shot", "more")  # 打った言葉が同じでも例として動かさない（撮る画面を開く物など）
ENV_NEXT_PREVIEW = "SEED_NEXT_PREVIEW"  # 見本: Claude の一言を「言葉|言葉」で。返事が来たら入れ替わる
CARD_OF = {
    "plan_show": "plan",
    "published": "published",
    "others": "others",
    "plants": "plants",
    "settings": "settings",
}


def today() -> dt.date:
    return dt.date.today()


def base_keys(app: App) -> list[str]:
    """今までの並び。観察が無い時は「まず一枚」と設定だけ。手元の Claude が無い端末は、AI 無しの物を先に。"""
    if not app.folder.list_observations():
        return ["first", "settings"]  # 繋がる前でも設定（PC を探す、鍵、招待コード）を開けるように
    plan = "plan_show" if app.folder.plan.exists() else "plan_make"
    keys = [
        "landform",
        "by_place",
        "name_it",
        "wrong",
        "past",
        "soil_q",
        "track",
        plan,
        "publish",
        "others",
        "plants",
        "published",
        "settings",
    ]
    if any(app.folder.public.glob("*.md")) if app.folder.public.exists() else False:
        keys.remove("published")
        keys.insert(2, "published")
    if not can_talk(app):
        keys.sort(key=lambda k: EXAMPLES[k].needs_claude)
    return keys


def open_question(app: App, name: str) -> str | None:
    """その観察の読みに Claude の問い（「問い: …」の行）が在り、まだ答えていなければ、その問い。"""
    try:
        obs = Observation.read(app.folder.observations / f"{name}.md")
    except (ValueError, TypeError, OSError, yaml.YAMLError):
        return None
    q = H.question(obs)
    return q if q and not H.answered(obs, q) else None


def days_since(name: str) -> int:
    """観察の名（日-時刻）の日から今日まで、何日か。名が読めなければ 0。"""
    try:
        return (today() - dt.date.fromisoformat(name[:10])).days
    except ValueError:
        return 0


def unsent_draft(app: App) -> dict | None:
    """この窓で見せた公開の下書きで、まだ「出す」を押していない物（新しい物）。"""
    return next((i for i in reversed(talk_state(app)) if i.get("draft") and not i.get("sent")), None)


def scene_keys(app: App) -> list[str]:
    """場面から選ぶ例。コードで選び、AI も命令も呼ばない（準備は、開いた時に見た app.ready の結果を使う）。"""
    out: list[str] = []
    needs = app.ready.get("needs") or []
    items = talk_state(app)
    fixing = bool(items) and bool(items[-1].get("fix"))  # 直前の文の下に直し方のボタンが在る: 二重に出さない
    if "phone_read" in needs:
        out.append("find_pc")
    elif needs and not fixing:
        out.append("setup")
    paths = app.folder.list_observations()
    if not paths:
        out.append("first")
        return out
    name = paths[-1].stem
    if open_question(app, name):
        out.append("answer")
    if app.state.get("just_read") == name:  # 写真を送って、読みが返った直後
        out += ["wrong", "name_it"]
    if unsent_draft(app) is not None or app.folder.unsent_drafts():
        out.append("show_draft")
    if days_since(name) >= GAP_DAYS:
        out += ["today_shot", "compare"]
    return out


def next_words(app: App) -> list[str]:
    """Claude が前の返事の終わりに付けた次の一言（画面にだけ。記録に残さない）。無ければ見本の環境変数。"""
    words = app.state.get("next_words")
    if words is None:
        raw = os.environ.get(ENV_NEXT_PREVIEW)
        if not raw:
            return []
        _, words = P.split_next_words("\n".join(P.NEXT_WORDS_MARK + w.strip() for w in raw.split("|")))
    return list(words)


def examples(app: App, everything: bool = False) -> list[str]:
    """入力の上に出す例の鍵。場面の物、Claude の一言、今までの並びの順に、同じ言葉は一つにして三つまで、
    最後に「ほかに何ができますか」。everything は「ほかに何ができますか」の答え（今までの並びと、AI 無しの物）。"""
    if everything:
        return [*base_keys(app), *TOOLS]
    out: list[str] = []
    seen: set[str] = set()
    for k in [*scene_keys(app), *(SAY + w for w in next_words(app)), *base_keys(app)]:
        label = example_label(app, k).casefold()
        if k == "more" or k in out or label in seen:
            continue
        out.append(k)
        seen.add(label)
        if len(out) == EXAMPLES_SHOWN:
            break
    return [*out, "more"]


def first_photo_text(app: App) -> str:
    """最初の一枚の案内。PC にはカメラが無いので、スマートフォンの写真を移して選ぶ言い方にする。"""
    return app.t("talk_first_photo_pc" if capture.is_pc(app) else "talk_first_photo")


def example_label(app: App, key: str) -> str:
    if key.startswith(SAY):
        return key[len(SAY) :]
    if key in ("first", "today_shot") and capture.is_pc(app):
        return app.t(f"ex_{key}_pc")
    return app.t(f"ex_{key}")


def example_of(app: App, text: str) -> str | None:
    """打った言葉が例の言葉そのままなら、その鍵。"""
    from seed.app.strings import STRINGS

    t = text.strip()
    for key in EXAMPLES:
        if key in NOT_TYPED:
            continue
        if any(STRINGS[lg].get(f"ex_{key}") == t for lg in STRINGS):
            return key
    return None


async def run_example(app: App, key: str) -> None:
    """例を押した、か、例の言葉を打った。人の言葉として出し、答えを下に出す。

    消す（残さない物）と公開は、ここでは動かない: 消すは「消す」の二度押し、公開は下書きの全文と「出す」を通る。
    """
    app.state.pop("just_read", None)  # 読みが返った直後の例は、次に何かを押すまで
    if key.startswith(SAY):  # Claude の付けた一言: 文そのものを本人の言葉として
        await say_words(app, key[len(SAY) :])
        return
    ex = EXAMPLES[key]
    if key in ("first", "today_shot"):
        await add_photos(app, "")
        return
    if key == "setup":
        from seed.app import setup

        await setup.open_setup(app)
        return
    if key == "find_pc":
        app.show_settings()
        return
    if key == "answer":
        start_answer(app)
        return
    phrase = app.t(f"ex_{key}")
    if key == "compare":  # Claude が在れば Claude へ。無ければ場所ごとに時の順に並べる（AI 無し）
        if can_talk(app):
            await say_words(app, phrase)
            return
        add(app, who="me", text=phrase)
        add(app, who="claude", places=True)
        app.refresh()
        return
    if key == "show_draft":
        add(app, who="me", text=phrase)
        show_draft(app)
        app.refresh()
        return
    if key in TOOLS:
        add(app, who="me", text=phrase)
        await run_tool(app, key)
        app.refresh()
        return
    if key in ("landform", "soil_q"):  # 打った言葉と同じに Claude へ。土地の画面は「この土地」
        if can_talk(app):
            await send(app, phrase, as_example=False)
        else:  # Claude が無い時は、資料を並べた「この土地」の画面へ（頼んだ言葉を記録の said にしない）
            await app.go("/p/land")
        return
    if key == "past":
        await app.go("/p/land")
        return
    if ex.needs_claude and can_talk(app):
        await send(app, phrase, as_example=False)
        return
    add(app, who="me", text=phrase)
    if ex.needs_claude:
        say(app, app.t("ex_on_pc", phrase=phrase))
    elif key in CARD_OF:
        add(app, card=CARD_OF[key])
    elif key == "by_place":
        add(app, who="claude", places=True)
    elif key == "wrong":
        say(app, app.t("ex_wrong_how"))
    elif key == "more":
        add(app, who="claude", text=app.t("ex_more_intro"), examples=examples(app, everything=True))
    elif key == "name_it":
        await name_latest(app)
    app.refresh()


async def name_latest(app: App) -> None:
    """一番新しい観察の今日の一枚の草の名を、Pl@ntNet で確かめる（AI の読みではない）。"""
    from seed import identify
    from seed.cli import identify_photos

    name = last_name(app)
    obs = Observation.read(app.folder.observations / f"{name}.md") if name else None
    rel = H.today(obs)[0] if obs else None
    if obs is None or rel is None:
        say(app, first_photo_text(app))
        return
    via = "local" if identify.available() else "server"
    if via == "server" and not app.settings.invite:
        ask_invite(app)
        return
    if not await consent.plant_ok(app, via):  # 外の AI に送る前の許し（設計書 §5.30 の 1）
        return
    app.state["pending"] = {"text": "", "photos": []}
    app.refresh()
    try:
        added = await asyncio.to_thread(identify_photos, app.settings, app.folder, obs, [H.stem(rel)], via)
        obs.write(app.folder.observation_path(obs))
        names = [n[1] for n in (H.plant_name(l) for l in added) if n]
        text = app.t("ex_name_result", names="、".join(names)) if names else app.t("identify_none")
        add(app, who="claude", text=text, photos=[rel])
    except (ClientError, photos.PhotoError) as ex:
        say(app, error_text(ex, app.lang, server=app.settings.server))
    finally:
        app.state.pop("pending", None)


def start_answer(app: App) -> None:
    """「問いに答える」: 送らずに、次に書く一行を一番新しい観察の問いへの答えにする（入力欄の言い出しが変わる）。"""
    name = last_name(app)
    if name is None or open_question(app, name) is None:
        return
    app.state.pop("talk_to", None)
    app.state["answer_to"] = name
    app.refresh()


def keep_answer(app: App, name: str, text: str) -> bool:
    """問いへの答えを、記録の形（said の行に「（問い: …）」を添える。highlights.answer_line）で残す。AI は呼ばない。"""
    path = app.folder.observations / f"{name}.md"
    try:
        obs = Observation.read(path)
    except (ValueError, TypeError, OSError, yaml.YAMLError):
        return False
    q = H.question(obs)
    if not q or H.answered(obs, q):
        return False
    obs.record.append(H.answer_line(q, text, app.lang))
    obs.write(path)
    add(app, who="me", text=text)
    say(app, app.t("talk_answer_kept"))
    return True


def show_draft(app: App) -> None:
    """「下書きを見せて」: まだ出していない下書きを、今のファイルの全文と「出す」で下に出し直す（前の物は外す）。

    この窓に無ければ、public/ のまだ送っていない物（手元の Claude Code が作った物など）の一番新しい一つ。
    """
    item = unsent_draft(app)
    if item is not None:
        talk_state(app).remove(item)
        add_draft(app, item["draft"])
        return
    files = app.folder.unsent_drafts()
    if not files:
        say(app, app.t("talk_draft_missing"))
        return
    add_draft(app, files[0].relative_to(app.folder.root).as_posix())


def tool_text(app: App, key: str) -> str:
    """命令（seed ledger sum など）と同じ関数を、子を立てずに呼び、出す文を返す。AI は呼ばない。"""
    import argparse

    from seed import cli

    month = today().strftime("%Y-%m")
    fn, args = {
        "ledger": (cli.cmd_ledger, argparse.Namespace(act="sum", month=month)),
        "lots": (cli.cmd_lot, argparse.Namespace(act="list")),
        "weather": (cli.cmd_weather, argparse.Namespace(act="show", month=month)),
        "marks": (cli.cmd_marks, argparse.Namespace(key=None, all=False, json=False)),
        "keep": (cli.cmd_keep, argparse.Namespace(level=None, bulk=None)),  # 見るだけ（変えない。下にボタン）
    }[key]
    return cli.captured(fn, app.settings, args, voice=app_voice(app))[1]


def app_voice(app: App) -> tuple[str, ...]:
    """アプリの言い方の鍵の後ろの語（strings.VOICE）。命令を指す文の代わりに、アプリの言い方の文を使う。

    手元の Claude Code で話す時は、命令（seed weather fetch など）を Claude が走らせられるので、言えば済む事を書く
    （`_app_local`）。自分の鍵とサーバーの Claude はその道具を持たないので、無い事だけ（`_app`）。
    """
    return ("_app_local", "_app") if can_talk_local(app) else ("_app",)


async def run_tool(app: App, key: str) -> None:
    if key == "prune":
        prune_offer(app)
        return
    try:
        text = await asyncio.to_thread(tool_text, app, key)
    except (OSError, ValueError) as ex:
        say(app, error_text(ex, app.lang))
        return
    say(app, text or app.t("talk_done"), **({"keep_levels": True} if key == "keep" else {}))


def set_keep(app: App, level: str) -> None:
    """残す量のボタン。`seed keep <量>` と同じ関数で seed.toml に書き、変えた事を一行で。下げても消さない（二度押しにしない）。

    下げて、残さない物が在れば、「残さない物を消したい」の例を添える（消すのはそこの二度押しだけ）。
    """
    from seed import cli
    from seed import keep as keep_mod

    st = app.settings
    before = st.keep
    if level == before or level not in keep_mod.LEVELS:
        return
    code, _ = cli.captured(lambda s_, _a: 0 if cli._set_keep(s_, level) else 1, st, None)
    if code:
        return
    line = app.t("keep_changed", desc=app.t(f"keep_btn_{level}"))
    if keep_mod.rank(level) < keep_mod.rank(before) and keep_mod.prune_plan(st.records, level):
        say(app, line + "\n" + app.t("keep_lowered"), examples=["prune"])
    else:
        say(app, line)


def keep_controls(app: App) -> ft.Control:
    """三つの量のボタン。今の量の物は押せない。"""
    from seed import keep as keep_mod

    def press(level: str):
        def go(e) -> None:
            if app.state.get("pending"):
                return
            set_keep(app, level)
            app.refresh()

        return go

    return ft.Row(
        [
            ft.OutlinedButton(
                app.t(f"keep_btn_{level}"),
                on_click=press(level),
                disabled=level == app.settings.keep,
                data=level,
            )
            for level in keep_mod.LEVELS
        ],
        wrap=True,
        spacing=8,
        run_spacing=8,
    )


def prune_offer(app: App) -> None:
    """残さない物（seed prune と同じ keep.prune_plan）を、何を何 MB と見せる。消すのは「消す」の二度押し。"""
    from seed import keep as keep_mod

    st = app.settings
    plan = keep_mod.prune_plan(st.records, st.keep)
    if not plan:
        say(app, app.t("prune_nothing", keep=st.keep))
        return
    lines = [app.t("prune_item", path=p, mb=keep_mod.mb(b)).strip() for p, b in plan]
    lines.append(app.t("prune_total", keep=st.keep, mb=keep_mod.mb(sum(b for _, b in plan))))
    say(app, "\n".join(lines), prune=[str(p) for p, _ in plan])


async def prune_now(app: App, item: dict) -> None:
    """二度目の「消す」。見せた物のうち、今も keep で残さない物だけを消す（見せた物より広げない）。"""
    from seed import keep as keep_mod

    item["done"] = True
    st = app.settings
    shown = set(item.get("prune") or [])
    plan = [(p, b) for p, b in keep_mod.prune_plan(st.records, st.keep) if str(p) in shown]
    if not plan:
        say(app, app.t("prune_nothing", keep=st.keep))
        return
    freed = await asyncio.to_thread(keep_mod.prune, plan)
    say(app, app.t("prune_done", n=len(plan), mb=keep_mod.mb(freed)))


def prune_controls(app: App, item: dict) -> list[ft.Control]:
    """「消す」→「本当に消す」（二度押し。端末で y と答えるのと同じ）。消した後は押せない。"""
    sure = bool(item.get("sure"))

    async def press(e) -> None:
        if item.get("done") or app.state.get("pending"):
            return
        if not item.get("sure"):
            item["sure"] = True
            app.refresh()
            return
        await prune_now(app, item)
        app.refresh()

    button = (ft.FilledButton if sure else ft.TextButton)(
        app.t("prune_run_sure") if sure else app.t("prune_run"),
        icon=ft.Icons.DELETE_OUTLINE,
        on_click=press,
        disabled=bool(item.get("done")),
    )
    return [theme.muted(app.t("prune_twice")), button]


EXAMPLE_ICONS = {
    "first": ft.Icons.PHOTO_CAMERA_OUTLINED,
    "today_shot": ft.Icons.PHOTO_CAMERA_OUTLINED,
    "setup": ft.Icons.CHECKLIST,
    "find_pc": ft.Icons.SEARCH,
    "answer": ft.Icons.HELP_OUTLINE,
    "more": ft.Icons.MORE_HORIZ,
}


def example_chips(app: App, keys: list[str], one_line: bool = False) -> ft.Control:
    """例の並び。入力の上では一行で横に送る（狭いスマートフォンでもやり取りの場所を取らない）。返事の中では折り返す。"""

    def press(key: str):
        async def h(e) -> None:
            if app.state.get("pending"):
                return
            await run_example(app, key)

        return h

    # 折り返す時は、二行になった札の字が枠に触れないように上下にも余白を
    style = None if one_line else ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=16, vertical=10))
    chips = []
    for k in keys:
        icon = EXAMPLE_ICONS.get(k)
        chips.append(ft.OutlinedButton(example_label(app, k), icon=icon, on_click=press(k), style=style))
    if one_line:
        # ADAPTIVE: PC と Web では横の棒が出て、マウスでも右の札まで送れる（ホイールとドラッグでは横に動かない）。
        # 棒が札の枠に重ならないよう、棒の出る所だけ下を空ける
        bar = (
            bool(getattr(app.page, "web", False)) or getattr(app.page, "platform", None) not in capture.MOBILE
        )
        row = ft.Row(chips, spacing=6)
        return ft.Row(
            [ft.Container(row, padding=ft.Padding.only(bottom=12 if bar else 0))],
            scroll=ft.ScrollMode.ADAPTIVE,
        )
    return ft.Row(chips, wrap=True, spacing=6, run_spacing=6)


# ---------------------------------------------------------------- 返事の中の写真


IMG_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
# 外す絵の書き方（検-030）。題付き・<道>・空白入りの inline、参照の形と、その定義の行、HTML の <img>
IMG_ANY_RE = re.compile(
    r"""!\[([^\]]*)\]\(\s*(?:<([^>]*)>|([^)\s]*))(?:\s+(?:"[^"]*"|'[^']*'|\([^)]*\)))?\s*\)"""
)
IMG_REF_RE = re.compile(r"!\[([^\]]*)\](?:\[[^\]]*\])?")
# 定義の行。URL は `[名]:` と同じ行か、次の一行に書ける（CommonMark の形。次の行の形も外す。検-057）
REF_DEF_RE = re.compile(r"^ {0,3}\[[^\]]+\]:[ \t]*(?:\n[ \t]*)?\S.*$", re.MULTILINE)
HTML_IMG_RE = re.compile(r"<img\b[^>]*>?", re.IGNORECASE)
MIN_STEM = 4  # これより短い名（1、2 など）は、文の中の数と取り違えるので写真の名として探さない


def photo_index(folder: Folder) -> dict[str, Observation]:
    """写真の相対の道 → それを持つ観察。"""
    out: dict[str, Observation] = {}
    for path in folder.list_observations():
        try:
            obs = Observation.read(path)
        except (ValueError, TypeError, OSError, yaml.YAMLError):
            continue
        for rel in obs.photos:
            out.setdefault(rel, obs)
    return out


def safe_rel(folder: Folder, ref: str, known: dict[str, Observation]) -> str | None:
    """返事の中の絵の道を、記録の写真の相対の道に。フォルダーの外、知らない写真は None。"""
    if not ref or ref.startswith(("/", "\\")) or "://" in ref:
        return None
    try:
        target = (folder.root / ref).resolve()
        rel = target.relative_to(folder.root.resolve()).as_posix()
    except (OSError, ValueError):
        return None
    return rel if rel in known else None


def plain_images(text: str, folder: Folder, known: dict[str, Observation]) -> str:
    """絵の書き方を、フォルダーの中の写真は `![一言](道)` の一行の形に揃え、ほかは一言だけにする（検-030）。

    題付き、<道>、空白入り、行を跨ぐ一言の inline と、参照の形（`![a][r]`、`![a][]`、`![a]`）、参照の定義の行、
    HTML の <img> を外す。外の URL を Markdown に渡さない（絵を取りに行く時に外へ出ないように）。"""

    def inline(m: re.Match) -> str:
        alt = " ".join(m.group(1).split())
        ref = m.group(2) if m.group(2) is not None else m.group(3)
        return f"![{alt}]({ref})" if safe_rel(folder, ref.strip(), known) else alt

    # 外した後に、残りの字が新しい絵の形を作る事が在る（入れ子 `![![a](x)](http://…)` など）。残すのは、
    # その都度 safe_rel で道を確かめた写真だけ。変わらなくなるまで繰り返す（変える時は毎回字が減るので止まる）
    while True:
        before = text
        text = IMG_ANY_RE.sub(inline, text)
        text = REF_DEF_RE.sub("", text)
        text = HTML_IMG_RE.sub("", text)
        keep = {m.start() for m in IMG_RE.finditer(text) if safe_rel(folder, m.group(2), known)}
        text = IMG_REF_RE.sub(
            lambda m, keep=keep: m.group(0) if m.start() in keep else " ".join(m.group(1).split()), text
        )
        if text == before:
            return text


def reply_parts(text: str, folder: Folder, known: dict[str, Observation]) -> list[tuple[str, object]]:
    """返事を、文の塊と写真の並びに分ける。写真は `![一言](photos/…)` と、写真の名（ファイルの名の幹）。
    写真の並びは (道, 一言) の並び。一言は写真の下に添える（名で指した写真は空）。"""
    text = plain_images(text, folder, known)
    stems = {Path(r).stem: r for r in known if len(Path(r).stem) >= MIN_STEM}
    parts: list[tuple[str, object]] = []
    buf: list[str] = []

    def flush() -> None:
        # 写真を抜いた後の字に、もう一度掃除を掛ける。抜いた所の前後（`!` と `[一言](外)` など）が、新しい絵の
        # 書き方を作る事が在る（検-057）。残す写真はもう抜いたので、絵の書き方は全部、一言だけになる
        block = plain_images("\n".join(buf), folder, {})
        if block.strip():
            parts.append(("text", block.strip("\n")))
        buf.clear()

    for line in text.splitlines():
        caps: dict[str, str] = {}  # 写真の道 → 一言（絵の代わりの文）。同じ写真は先のが勝つ
        for m in IMG_RE.finditer(line):
            r = safe_rel(folder, m.group(2), known)
            if r:
                caps.setdefault(r, m.group(1).strip())
        rels = list(caps)
        # 絵の書き方は全部外す（出せない物は一言だけ残す。フォルダーの外の道を Markdown に渡さない）
        rest = IMG_RE.sub(lambda m: "" if safe_rel(folder, m.group(2), known) else m.group(1), line)
        for n in H.names_in(rest, list(stems)):
            if stems[n] not in caps:
                caps[stems[n]] = ""
        rels = list(caps)
        if rest.strip() or not rels:
            buf.append(rest)
        if rels:
            flush()
            if parts and parts[-1][0] == "photos":
                have = parts[-1][1]
                have.extend((r, caps[r]) for r in rels if r not in {x for x, _ in have})  # type: ignore[union-attr]
            else:
                parts.append(("photos", [(r, caps[r]) for r in rels]))
    flush()
    return parts


def photos_strip(
    app: App,
    rels: list[str],
    known: dict[str, Observation],
    size: float,
    captions: dict[str, str] | None = None,
) -> ft.Control:
    """写真を並べる。captions を渡すと、各写真の下に一言（無ければ付いたタグ）を添える。"""
    tags = {id(o): H.tags_of(o) for o in {id(known[r]): known[r] for r in rels if r in known}.values()}
    shots = [photo.Shot(known[r], r, tags[id(known[r])].get(H.stem(r), [])) for r in rels if r in known]
    if captions is None:
        return photo.strip(app, shots, size)
    return photo.captioned_strip(app, shots, captions, size)


def reply_controls(app: App, text: str) -> list[ft.Control]:
    known = photo_index(app.folder)
    out: list[ft.Control] = []
    for kind, val in reply_parts(text, app.folder, known):
        if kind == "text":
            out.append(ft.Markdown(str(val), selectable=True))
        else:
            pairs = list(val)  # type: ignore[arg-type]
            caps = {r: c for r, c in pairs}
            out.append(photos_strip(app, [r for r, _ in pairs], known, photo.SMALL * 0.75, caps))
    return out


def places_controls(app: App) -> list[ft.Control]:
    """写真を場所ごとに、時の順に（album.by_place。AI は使わない）。"""
    known = photo_index(app.folder)
    spots = album.by_place(app.folder)
    if not spots:
        return [words_text(app.t("photos_none_cli"))]
    out: list[ft.Control] = []
    for sp in spots:
        out.append(theme.subheading(album.spot_heading(sp, app.lang)))
        for day, group in album.days(sp):
            out.append(theme.muted(day))
            out.append(photos_strip(app, [s.rel for s in group], known, photo.TINY))
    return out


def composer(app: App) -> ft.Control:
    """一番下の入力。写真を足すボタン、一行の欄、送るボタン。アプリで文字を打てる所はここだけ。"""
    t = app.t
    busy = bool(app.state.get("pending"))
    to = app.state.get("talk_to")
    secret = bool(app.state.get("await_key"))
    if secret:
        hint = t("talk_hint_key")
    elif app.state.get("await_server"):
        hint = t("talk_hint_server")
    elif app.state.get("await_invite"):
        hint = t("talk_hint_code") if app.state.get("invite_digits") else t("talk_hint_invite")
    elif to:
        hint = t("talk_hint_to", to=to)
    elif app.state.get("answer_to"):  # 「問いに答える」を押した: 次の一行は問いへの答え
        hint = t("talk_hint_answer")
    else:
        hint = t("talk_hint")
    box = ft.TextField(
        hint_text=hint,
        expand=True,
        border_radius=24,
        dense=True,
        keyboard_type=ft.KeyboardType.NUMBER if app.state.get("invite_digits") else ft.KeyboardType.TEXT,
        autocorrect=not (app.state.get("await_invite") or app.state.get("await_server") or secret),
        password=secret,  # 鍵は画面に出さない
        shift_enter=not secret,
        min_lines=1,
        max_lines=1 if secret else 4,
    )

    def take() -> str:
        text = box.value or ""
        box.value = ""
        return text

    async def go(e=None) -> None:
        if not app.state.get("pending"):
            await send(app, take())

    async def photos_button(e) -> None:
        if not app.state.get("pending"):
            await add_photos(app, take())

    async def library_button(e) -> None:
        if not app.state.get("pending"):
            await add_library(app, take())

    box.on_submit = go
    shoot = capture.available(app.page)
    row: list[ft.Control] = [
        ft.IconButton(
            ft.Icons.PHOTO_CAMERA_OUTLINED if shoot else ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED,
            tooltip=t("capture_shoot") if shoot else t("choose_photos"),
            on_click=photos_button,
            disabled=busy,
        ),
        box,
        ft.IconButton(ft.Icons.SEND, tooltip=t("talk_send"), on_click=go, disabled=busy),
    ]
    if shoot and capture.library_available(app.page):  # 撮るの横に、写真ライブラリーから選ぶ印
        row.insert(
            1,
            ft.IconButton(
                ft.Icons.PHOTO_LIBRARY_OUTLINED,
                tooltip=t("pick_library"),
                on_click=library_button,
                disabled=busy,
            ),
        )
    if to:

        def cancel_to(e) -> None:
            app.state.pop("talk_to", None)
            app.refresh()

        row.insert(1, ft.IconButton(ft.Icons.CLOSE, tooltip=t("talk_to_cancel"), on_click=cancel_to))
    elif app.state.get("answer_to"):

        def cancel_answer(e) -> None:
            app.state.pop("answer_to", None)
            app.refresh()

        row.insert(1, ft.IconButton(ft.Icons.CLOSE, tooltip=t("talk_answer_cancel"), on_click=cancel_answer))
    bar = ft.Row(row, spacing=4, vertical_alignment=ft.CrossAxisAlignment.END)
    if app.whole:  # プロジェクト全体: 写真と公開は畑を選んでから
        return ft.Column([theme.muted(t("talk_whole_pick")), bar], spacing=4, tight=True)
    return bar


def view(app: App) -> ft.View:
    if app.state.get("capture") is not None:  # 撮っている間は、撮る画面だけ
        done = end_capture(app)
        return capture.view(app, done, done)  # 画面いっぱいのカメラ（上の帯も出さない）
    # 新しい物が下。reverse で下から積み、開いた時から一番新しい所が見える
    lines = ft.ListView(
        list(reversed(conversation(app))),
        spacing=16,
        expand=True,
        reverse=True,
        padding=ft.Padding.only(bottom=8),
    )
    hold = hold_link.talk_card(app)  # 預かり: Claude のアプリで話す案内（設計書 §5.27 の 24）
    body = ft.Column(
        [lines, *([hold] if hold else []), example_chips(app, examples(app), one_line=True), composer(app)],
        spacing=10,
        expand=True,
    )
    return app.frame("/", body)


def end_capture(app: App):
    async def done(paths: list | None = None) -> None:
        if app.state.get("capture") is None:
            return  # もう出た（二度押し）
        sess = app.state.pop("capture", None)
        app.state.pop("capture_parts", None)
        text = app.state.pop("capture_text", "")
        app.page.run_task(capture.send_pending_videos, app)  # 撮った動画は、カメラを出た時に PC へ
        saved = True
        if paths:
            saved = await send(app, text, paths) is not False  # 取り込みが済んでから、一時の場所を消す
        else:
            app.refresh()
        keep_dir = False
        if not saved and sess is not None:
            # 取り込めなかった（円盤が一杯、形の違いなど）。Pictures/seed の写しが無い端末（iPhone）では、一時の
            # 場所の物が唯一の写し。記録の中に移して残す。移せなければ一時の場所を消さない（検-061 の 3）
            try:
                dest = await asyncio.to_thread(sess.keep_unsaved, app.folder.photos)
            except OSError:
                keep_dir = True
            else:
                rel = dest.relative_to(app.folder.root).as_posix() + "/"
                note_unsaved(app, app.t("capture_unsaved", path=rel))
                app.refresh()
        if sess is not None:
            sess.close(keep_dir)  # 消した物（一時のごみ箱）もここで本当に消える

    return done


def note_unsaved(app: App, text: str) -> None:
    """取り込めなかった誤りの文（send_photos が足した一番下の物）に、写真を残した事を添える。無ければ新しく言う。"""
    items = talk_state(app)
    last = items[-1] if items else None
    if last is not None and last.get("who") == "claude" and last.get("text"):
        last["text"] = f"{last['text']} {text}"
    else:
        say(app, text)


# ---------------------------------------------------------------- この土地の成り立ち（AI 無し。land.py）

LAND_ASKS = ("soil", "history")
LAND_WORDS = (
    "土壌", "地質", "地形", "標高", "洪水", "浸水", "土砂", "断層", "歴史", "地名", "史跡", "昔",
    "soil", "geolog", "landform", "elevation", "flood", "hazard", "history", "historic",
)  # fmt: skip


def is_land_line(f: Found) -> bool:
    """写真を名で指さず、土・地形・水の区域・歴史に触れた行（土地の資料から分かる事）。"""
    low = f.line.text.lower()
    return not f.photos and any(w in low for w in LAND_WORDS)


async def place_data(app: App, quiet: bool = False) -> bool:
    """place.md に土地の資料の行（照会）が在るか。無ければ照会する（手元の照会、無ければサーバーの照会）。"""
    if app.folder.place_data():
        return True
    c = land.center(app.folder)
    if c is None:
        if not quiet:
            say(app, app.t("land_need_photo"))
        return False
    from seed import lookup as L

    if not L.available() and not app.settings.invite:
        if not quiet:
            ask_invite(app)
        return False
    try:
        if L.available():
            lines = await asyncio.to_thread(L.data_lines, c[0], c[1], app.lang)
        else:
            lines = await app.call("lookup", c[0], c[1])
    except ClientError as ex:
        if not quiet:
            say(app, error_text(ex, app.lang, server=app.settings.server))
        return False
    if lines:
        app.folder.add_place_data(lines)
    elif not quiet:
        say(app, app.t("land_none"))
    return bool(lines)
