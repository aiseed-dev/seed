# SPDX-License-Identifier: AGPL-3.0-or-later
"""スマートフォンの写真ライブラリーから選ぶ（撮るの横の印、拡張 seed_media_pick）。写真の撮った所と時が残る事。

拡張の端末の側（Kotlin と Swift）はここでは動かない。偽の拡張（FakeMediaPick）が、端末の側の返す形
（{"path", "kind", "original"}）で、seed-pick/ に置いた写しを返す。
"""

import asyncio
import datetime as dt
import json
import sys
import types
from typing import ClassVar

import flet as ft
import pytest
from test_app import FakePage, walk
from test_bundle import mp4
from test_photos import make_jpeg

from seed import bundle, photos
from seed.app import capture, talk
from seed.app.main import App


def run(coro):
    return asyncio.run(coro)


class FakeMediaPick:
    """拡張の MediaPick の代わり。渡された max を覚え、端末の側と同じ形で返す。"""

    made: ClassVar[list] = []
    picks: ClassVar[list | None] = []  # 次の pick で返す道の並び（None は何も選ばずに閉じた）

    def __init__(self):
        FakeMediaPick.made.append(self)
        self.calls: list[int] = []

    async def pick(self, max: int = 6):
        self.calls.append(max)
        paths = FakeMediaPick.picks
        if paths is None:
            return []
        kind = {".mov": "video", ".mp4": "video"}
        return [
            {"path": str(p), "kind": kind.get(p.suffix.lower(), "photo"), "original": None} for p in paths
        ]


@pytest.fixture
def ext(monkeypatch):
    """拡張が入っている（スマートフォンのアプリ）。"""
    mod = types.ModuleType("seed_media_pick")
    mod.MediaPick = FakeMediaPick
    monkeypatch.setitem(sys.modules, "seed_media_pick", mod)
    FakeMediaPick.made = []
    FakeMediaPick.picks = []
    return FakeMediaPick


@pytest.fixture
def app(seedfolder):
    a = App(FakePage(), str(seedfolder))
    a.lang = "ja"
    return a


def phone(app, platform=ft.PagePlatform.IOS):
    app.page.platform = platform
    return app


def picks(tmp_path):
    """端末の一時の場所（拡張が写す seed-pick/）。"""
    d = tmp_path / "cache" / "seed-pick"
    d.mkdir(parents=True, exist_ok=True)
    return d


def said(app) -> list[str]:
    return [m.get("text", "") for m in talk.talk_state(app)]


def test_library_on_phones_with_the_extension_only(monkeypatch):
    monkeypatch.setitem(sys.modules, "seed_media_pick", None)  # 入っていない（import が ImportError）
    page = FakePage()
    page.platform = ft.PagePlatform.IOS
    assert not capture.library_available(page)
    monkeypatch.setitem(sys.modules, "seed_media_pick", types.ModuleType("seed_media_pick"))
    for platform in (ft.PagePlatform.IOS, ft.PagePlatform.ANDROID):
        page.platform = platform
        assert capture.library_available(page)
    page.web = True
    assert not capture.library_available(page)  # 画面の確かめ用のブラウザ
    page.web, page.platform = False, None
    assert not capture.library_available(page)  # PC


def test_pick_library_asks_the_extension_for_one_observation(app, ext, tmp_path):
    a = make_jpeg(picks(tmp_path) / "1-a.jpg")
    ext.picks = [a]
    assert run(app.pick_library()) == [a]
    assert run(app.pick_library()) == [a]
    assert len(ext.made) == 1 and ext.made[0].calls == [bundle.GROUP, bundle.GROUP]  # 口は一つを使い回す
    ext.picks = None  # 何も選ばずに閉じた
    assert run(app.pick_library()) == []


def test_pick_library_without_the_extension_is_empty(app, monkeypatch):
    monkeypatch.setitem(sys.modules, "seed_media_pick", None)
    assert run(app.pick_library()) == []


def composer_icons(app) -> list:
    """一番下の入力の並びの印（左から）。"""
    return [c.icon for c in talk.composer(app).controls if isinstance(c, ft.IconButton)]


def test_composer_has_the_library_icon_next_to_shoot_on_phones(app, ext):
    assert ft.Icons.PHOTO_LIBRARY_OUTLINED not in composer_icons(app)  # PC は今まで通り
    for platform in (ft.PagePlatform.ANDROID, ft.PagePlatform.IOS):
        phone(app, platform)
        assert composer_icons(app)[:2] == [ft.Icons.PHOTO_CAMERA_OUTLINED, ft.Icons.PHOTO_LIBRARY_OUTLINED]
    tips = [c.tooltip for c in walk(talk.composer(app)) if isinstance(c, ft.IconButton)]
    assert "写真ライブラリーから選ぶ" in tips


def no_reading(monkeypatch) -> list:
    """読みと土地の調べを止める（取り込みと観察までを見る）。作った観察を返す並び。"""
    obs = []

    async def no_read(app_, o, sources=None):
        obs.append(o)
        return False

    async def no_place(app_, quiet=False):
        return False

    monkeypatch.setattr(talk, "read_obs", no_read)
    monkeypatch.setattr(talk, "place_data", no_place)
    return obs


def test_picked_photos_keep_their_place_and_time_and_one_without_is_told(app, ext, tmp_path, monkeypatch):
    """写真の EXIF のまま記録に入る。場所の無い写真は場所なしで入れ、一行で言う（今いる所は使わない）。
    入れ終わったら、端末の一時の写しは消える。"""
    phone(app)
    d = picks(tmp_path)
    with_gps = make_jpeg(d / "1-0.jpg", taken="2026:11:20 09:10:11")
    no_gps = make_jpeg(d / "1-1.jpg", lat=None, lon=None, taken="2026:11:21 07:00:00")
    ext.picks = [with_gps, no_gps]
    obs = no_reading(monkeypatch)
    run(talk.add_library(app, "畑の様子"))

    kept = sorted(app.folder.photos.rglob("*.jpg"))
    assert [p.relative_to(app.folder.photos).as_posix() for p in kept] == [
        "2026-11-20/091011.jpg",
        "2026-11-21/070000.jpg",
    ]
    info = photos.exif_info(kept[0])
    assert info.lat == pytest.approx(34.0512, abs=1e-4) and info.lon == pytest.approx(134.2534, abs=1e-4)
    assert info.taken == dt.datetime(2026, 11, 20, 9, 10, 11)
    assert not photos.exif_info(kept[1]).has_coord
    assert [bool(o.location) for o in obs] == [True, False]  # 日ごとに二つの観察。場所を作らない
    assert any("写真 1 枚には撮った場所の情報が入っていませんでした" in t for t in said(app))
    assert list(d.iterdir()) == []  # 写しは消える（元は写真ライブラリーに在る）


def test_picked_photos_with_location_say_nothing_about_it(app, ext, tmp_path, monkeypatch):
    phone(app, ft.PagePlatform.ANDROID)
    ext.picks = [make_jpeg(picks(tmp_path) / "1-0.jpg")]
    monkeypatch.setattr(talk, "send", lambda *a, **kw: asyncio.sleep(0))
    run(talk.add_library(app, ""))
    assert not any("撮った場所" in t for t in said(app))


def test_copies_are_removed_even_when_adding_fails(app, ext, tmp_path, monkeypatch):
    phone(app)
    d = picks(tmp_path)
    ext.picks = [make_jpeg(d / "1-0.jpg")]

    async def broken(*a, **kw):
        raise RuntimeError("disk full")

    monkeypatch.setattr(talk, "add_picked", broken)
    with pytest.raises(RuntimeError):
        run(talk.add_library(app, ""))
    assert list(d.iterdir()) == []


def test_old_leftover_copies_go_but_new_ones_stay(tmp_path):
    import os
    import time

    d = picks(tmp_path)
    old, new, mine = d / "old.jpg", d / "new.jpg", d / "mine.jpg"
    for p in (old, new, mine):
        p.write_bytes(b"x")
    t = time.time() - 7200
    os.utime(old, (t, t))
    talk.drop_picked([mine])
    assert sorted(p.name for p in d.iterdir()) == ["new.jpg"]


def test_picked_video_goes_to_videos_with_its_place_and_is_sent_like_a_shot_one(app, ext, tmp_path):
    """iPhone の動画（.mov、所は moov/meta）も、撮る画面の動画と同じ videos/<日>/ に時と所の .json と一緒に置き、
    PC へ送る。端末の写しは動かす（二つ持たない）。"""
    phone(app)
    when = dt.datetime(2026, 11, 20, 0, 30, 0, tzinfo=dt.UTC)
    local = when.astimezone().replace(tzinfo=None)
    mov = picks(tmp_path) / "1-0.mov"
    data = quicktime(when, "+34.0802+134.4454+012.345/")
    mov.write_bytes(data)
    ext.picks = [mov]
    run(talk.add_library(app, ""))

    placed = app.folder.root / "videos" / local.strftime("%Y-%m-%d") / (local.strftime("%H%M%S") + ".mov")
    assert placed.read_bytes() == data and not mov.exists()  # バイトのまま、動かした
    side = json.loads(placed.with_suffix(".json").read_text(encoding="utf-8"))
    assert side["lat"] == 34.0802 and side["lon"] == 134.4454 and side["taken"] == local.isoformat()
    assert capture.unsent_videos(app.folder.root) == [placed]  # .mov も送る物に入る
    assert capture.send_pending_videos in app.page.tasks
    assert any("動画 1 本を置きました" in t for t in said(app))


def test_heic_that_could_not_be_turned_into_jpeg_is_left_out_without_stopping_the_jpegs(
    app, ext, tmp_path, monkeypatch
):
    """拡張が JPEG に直せずに元の HEIC を渡した時。スマートフォンには HEIC を開く部品が無いので、外して一行で言う。"""
    phone(app)
    monkeypatch.setattr(photos, "heic_ready", lambda: False)
    d = picks(tmp_path)
    heic = d / "1-0.heic"
    heic.write_bytes(b"\0\0\0\x18ftypheic" + b"\0" * 32)
    jpg = make_jpeg(d / "1-1.jpg")
    ext.picks = [heic, jpg]
    sent = []

    async def fake_send(app_, text, paths=None, as_example=True):
        sent.append([p.name for p in paths])

    monkeypatch.setattr(talk, "send", fake_send)
    run(talk.add_library(app, ""))
    assert sent == [["1-1.jpg"]]
    assert any("HEIC の写真 1 枚は JPEG に直せなかったので" in t for t in said(app))

    sent.clear()  # HEIC だけの時は「見つかりませんでした」と言わない
    heic.write_bytes(b"\0\0\0\x18ftypheic" + b"\0" * 32)
    ext.picks = [heic]
    run(talk.add_library(app, ""))
    assert sent == [] and not any("見つかりませんでした" in t for t in said(app))


def test_heic_the_extension_turned_into_jpeg_goes_in_with_its_place(app, ext, tmp_path, monkeypatch):
    """拡張が HEIC を JPEG に直して渡した時（Android の ImageDecoder、iPhone の ImageIO）。HEIC を開く部品が無くても、
    ほかの JPEG と同じに入り、撮った所と時が残る。直せなかった時の一行は出ない。"""
    phone(app, ft.PagePlatform.ANDROID)
    monkeypatch.setattr(photos, "heic_ready", lambda: False)
    jpg = make_jpeg(picks(tmp_path) / "1765150000000-0-PXL_20261207_010203.jpg", taken="2026:12:07 10:02:03")
    ext.picks = [jpg]
    obs = no_reading(monkeypatch)
    run(talk.add_library(app, ""))
    kept = sorted(app.folder.photos.rglob("*.jpg"))
    assert [p.relative_to(app.folder.photos).as_posix() for p in kept] == ["2026-12-07/100203.jpg"]
    assert photos.exif_info(kept[0]).has_coord and [bool(o.location) for o in obs] == [True]
    assert not any("直せなかった" in t or "撮った場所" in t for t in said(app))


def test_pc_pick_is_unchanged_for_heic(app, tmp_path, monkeypatch):
    """PC で選んだ時（library でない）は、HEIC も今まで通り取り込みへ渡す（pillow-heif の有無はそこで言う）。"""
    monkeypatch.setattr(photos, "heic_ready", lambda: False)
    heic = tmp_path / "pick" / "IMG_0006.HEIC"
    heic.parent.mkdir(parents=True)
    heic.write_bytes(b"\0\0\0\x18ftypheic" + b"\0" * 32)
    sent = []

    async def fake_send(app_, text, paths=None, as_example=True):
        sent.append([p.name for p in paths])

    monkeypatch.setattr(talk, "send", fake_send)
    run(talk.add_picked(app, "", [heic]))
    assert sent == [["IMG_0006.HEIC"]] and heic.exists()
    assert not any("撮った場所" in t or "直せなかった" in t for t in said(app))
    assert app.page.tasks == []


# ---------------------------------------------------------------- iPhone の動画の所（moov/meta）


def box(kind: bytes, body: bytes) -> bytes:
    return bundle.struct.pack(">I4s", 8 + len(body), kind) + body


def qt_meta(location: str, other: str = "com.apple.quicktime.make", full: bool = False) -> bytes:
    """iPhone の形の moov/meta: hdlr（mdta）、keys（鍵の名の並び）、ilst（番号の箱に data）。"""
    pack = bundle.struct.pack
    names = [other.encode(), bundle.QT_LOCATION]
    keys = pack(">I", 0) + pack(">I", len(names))
    keys += b"".join(pack(">I4s", 8 + len(n), b"mdta") + n for n in names)
    values = [b"Apple", location.encode()]
    ilst = b"".join(
        box(pack(">I", i + 1), box(b"data", pack(">I", 1) + pack(">I", 0) + v)) for i, v in enumerate(values)
    )
    hdlr = box(b"hdlr", b"\0" * 8 + b"mdta" + b"\0" * 13)
    body = hdlr + box(b"keys", keys) + box(b"ilst", ilst)
    return box(b"meta", (b"\0\0\0\0" if full else b"") + body)


def quicktime(taken_utc: dt.datetime, location: str, full: bool = False) -> bytes:
    secs = int((taken_utc - bundle.MP4_EPOCH).total_seconds())
    mvhd = box(b"mvhd", b"\0\0\0\0" + bundle.struct.pack(">II", secs, secs) + b"\0" * 88)
    moov = box(b"moov", mvhd + qt_meta(location, full=full))
    return box(b"ftyp", b"qt  \0\0\0\0qt  ") + box(b"mdat", b"\0" * 64) + moov


@pytest.mark.parametrize("full", [False, True])
def test_mp4_where_reads_the_iphone_location(tmp_path, full):
    when = dt.datetime(2026, 11, 20, 0, 30, 0, tzinfo=dt.UTC)
    p = tmp_path / "IMG_0007.MOV"
    p.write_bytes(quicktime(when, "+34.0802+134.4454+012.345/", full=full))
    got = bundle.mp4_where(p)
    assert got["lat"] == 34.0802 and got["lon"] == 134.4454
    assert got["taken"] == when.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")


def test_mp4_where_ignores_a_bad_or_missing_quicktime_location(tmp_path):
    when = dt.datetime(2026, 11, 20, 0, 30, 0, tzinfo=dt.UTC)
    p = tmp_path / "a.mov"
    p.write_bytes(quicktime(when, "+95.0+134.4/"))  # 緯度が範囲の外
    assert "lat" not in bundle.mp4_where(p)
    p.write_bytes(quicktime(when, "nowhere"))
    got = bundle.mp4_where(p)
    assert "lat" not in got and "taken" in got
    broken = quicktime(when, "+34.0802+134.4454/")
    p.write_bytes(broken[:-20])  # 途中で切れた
    assert "lat" not in bundle.mp4_where(p)


def test_mp4_where_still_reads_xyz(tmp_path):
    when = dt.datetime(2026, 11, 7, 8, 19, 51, tzinfo=dt.UTC)
    p = tmp_path / "v.mp4"
    p.write_bytes(mp4(when, "+34.0802+134.4454/"))
    assert bundle.mp4_where(p)["lat"] == 34.0802


def test_phone_app_makes_the_pick_service_when_it_opens(seedfolder, ext):
    page = FakePage()
    page.platform = ft.PagePlatform.ANDROID
    a = App(page, str(seedfolder))
    assert isinstance(a.media_pick, FakeMediaPick) and len(ext.made) == 1  # FilePicker と同じく、開いた時に
    assert App(FakePage(), str(seedfolder)).media_pick is None  # PC は作らない
