"""撮ったばかりの写真は、取り込みが失敗しても消さない（検-061 の 3）。

カメラを出ると、end_capture が取り込み（send_photos → photos.import_photos）を待ち、その後で一時の場所
（seed-shot-…）を消していた。取り込みが失敗しても消すので、Pictures/seed の写しが無い端末（iPhone）では、
写真が残らなかった。失敗した時は、記録のフォルダーの photos/.unsaved/<日時>/ に移す。
"""

from __future__ import annotations

import asyncio
import io
import shutil

import pytest
from PIL import Image
from test_app import FakePage

from seed import photos
from seed.app import capture, talk
from seed.app.main import App
from seed.app.strings import s


@pytest.fixture(autouse=True)
def no_lookup(monkeypatch):
    from seed import lookup as L

    monkeypatch.setattr(L, "available", lambda: False)


@pytest.fixture(autouse=True)
def no_device_pictures(monkeypatch):
    monkeypatch.delenv("SEED_DEVICE_PICTURES", raising=False)
    monkeypatch.setattr(capture, "send_pending_videos", lambda app: None, raising=False)


@pytest.fixture
def app(seedfolder):
    a = App(FakePage(), str(seedfolder))
    a.lang = "ja"
    a.folder.init()
    return a


def jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (160, 120), (80, 130, 60)).save(buf, "JPEG")
    return buf.getvalue()


def session(tmp_path) -> capture.Session:
    sess = capture.Session(dir=tmp_path / "seed-shot-x")
    sess.dir.mkdir()
    here = {"lat": 34.05, "lon": 134.25, "altitude": None, "heading": None, "accuracy": 5.0}
    sess.add(jpeg(), here)
    sess.add(jpeg(), here)
    return sess


def leave(app, sess) -> None:
    app.state["capture"] = sess
    done = talk.end_capture(app)
    asyncio.run(done(sess.paths()))


def unsaved(app) -> list:
    base = app.folder.photos / capture.UNSAVED
    return sorted(p for p in base.rglob("*.jpg")) if base.exists() else []


@pytest.mark.parametrize(
    "boom",
    [
        photos.PhotoError("not_image", "x.jpg", "bad"),
        OSError(28, "No space left on device"),
    ],
)
def test_failed_import_keeps_photos_in_folder(app, tmp_path, monkeypatch, boom):
    sess = session(tmp_path)
    names = sorted(p.name for p in sess.paths())

    def fail(*a, **k):
        raise boom

    monkeypatch.setattr(photos, "import_photos", fail)
    leave(app, sess)
    kept = unsaved(app)
    assert sorted(p.name for p in kept) == names
    assert not sess.dir.exists()  # 移した後の一時の場所は消える
    rel = kept[0].parent.relative_to(app.folder.root).as_posix()
    assert rel.startswith("photos/.unsaved/")
    words = [i.get("text") or "" for i in talk.talk_state(app)]
    assert any(rel in w for w in words), words  # 置き場を誤りの文に添える
    assert not list(app.folder.observations.glob("*.md"))  # 観察は作らない


def test_move_fails_keeps_temp(app, tmp_path, monkeypatch):
    sess = session(tmp_path)
    before = sorted(p.name for p in sess.paths())
    monkeypatch.setattr(photos, "import_photos", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))

    def no_move(*a, **k):
        raise OSError("cannot move")

    monkeypatch.setattr(shutil, "move", no_move)
    leave(app, sess)
    assert sess.dir.is_dir() and sorted(p.name for p in sess.dir.glob("*.jpg")) == before


def test_successful_import_still_cleans_up(app, tmp_path, monkeypatch):
    sess = session(tmp_path)

    async def no_read(*a, **k):
        return False

    monkeypatch.setattr(talk, "read_obs", no_read)
    leave(app, sess)
    assert not sess.dir.exists()
    assert unsaved(app) == []
    assert list(app.folder.photos.glob("*/*.jpg"))  # 取り込んだ写真は photos/<日>/ に


def test_unsaved_string_both_languages():
    for lang in ("ja", "en"):
        got = s("capture_unsaved", lang, path="photos/.unsaved/x/")
        assert "photos/.unsaved/x/" in got and got != "capture_unsaved"
