# SPDX-License-Identifier: AGPL-3.0-or-later
"""同じ秒に撮った別の写真を「入っている」と見なして消す命令を出さない（検-048）。"""

from __future__ import annotations

from pathlib import Path

from PIL import ExifTags, Image
from test_app import run, texts
from test_loose import app_proj, fake_read, make_app, no_lookup  # noqa: F401 - fixture

from seed import loose
from seed.app import talk

TAKEN = "2026:11:01 10:10:10"


def jpeg(path: Path, colour: tuple[int, int, int], taken: str = TAKEN) -> Path:
    img = Image.new("RGB", (40, 20), colour)
    exif = Image.Exif()
    exif.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.DateTimeOriginal] = taken
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "JPEG", exif=exif)
    return path


def project(tmp_path: Path) -> Path:
    root = tmp_path / "seed"
    jpeg(root / "fields" / "北" / "photos" / "2026-11-01" / "101010.jpg", (0, 160, 0))  # 緑一色
    (root / "fields" / "南").mkdir(parents=True)
    return root


def test_same_second_other_photos_are_only_maybe_and_not_removable(tmp_path):
    root = project(tmp_path)
    for name, colour in (("a.jpg", (200, 0, 0)), ("b.jpg", (0, 0, 200)), ("c.jpg", (0, 0, 0))):
        jpeg(root / "inbox" / name, colour)
    groups = loose.scan(root)
    (g,) = groups
    assert all(i.maybe for i in g.items)
    assert g.maybe == g.items and not g.loose  # 入れる候補には出さない（下の理由は loose.py の注）
    assert loose.removable(groups) == []


def test_same_content_photos_are_still_removable(tmp_path):
    root = project(tmp_path)
    src = root / "fields" / "北" / "photos" / "2026-11-01" / "101010.jpg"
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        (root / "inbox").mkdir(exist_ok=True)
        (root / "inbox" / name).write_bytes(src.read_bytes())
    groups = loose.scan(root)
    assert all(i.in_seed and not i.maybe for g in groups for i in g.items)
    assert loose.removable(groups) == [root / "inbox"]


def test_same_content_as_a_numbered_name_is_in(tmp_path):
    root = project(tmp_path)
    other = jpeg(root / "fields" / "北" / "photos" / "2026-11-01" / "101010-1.jpg", (9, 9, 9))
    (root / "inbox").mkdir()
    (root / "inbox" / "x.jpg").write_bytes(other.read_bytes())
    jpeg(root / "inbox" / "y.jpg", (50, 50, 50))  # 時刻だけ同じ
    items = {i.rel: i for g in loose.scan(root) for i in g.items}
    assert items["inbox/x.jpg"].in_seed and not items["inbox/x.jpg"].maybe
    assert items["inbox/y.jpg"].maybe
    assert loose.removable(loose.scan(root)) == []  # 一枚でも「たぶん」が在れば消してよいに数えない


def test_app_shows_maybe_apart_and_offers_no_rm(app_proj, monkeypatch):  # noqa: F811
    monkeypatch.setattr(talk, "read_on_server", fake_read)
    jpeg(app_proj / "fields" / "北" / "photos" / "2026-11-01" / "101010.jpg", (0, 160, 0))
    jpeg(app_proj / "inbox" / "a.jpg", (200, 0, 0))
    jpeg(app_proj / "inbox" / "b.jpg", (0, 0, 200))
    app = make_app(app_proj)
    run(talk.tell_loose(app))
    words = "\n".join(texts(talk.view(app)))
    assert app.t("loose_dir_maybe", folder="inbox", n=2) in words
    assert app.t("loose_dir_all", folder="inbox") not in words
    jpeg(app_proj / "島根" / "z.jpg", (200, 0, 0))  # 島根にも、時刻だけ同じ写真
    run(talk.tell_loose(app))
    run(talk.send(app, "島根のは南"))  # 島根の入っていない写真を入れても、島根の消す命令は出さない
    words = texts(talk.view(app))
    assert not any("rm -r" in w for w in words)
    assert app.t("loose_maybe_kept") in words
