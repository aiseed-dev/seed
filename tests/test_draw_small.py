# SPDX-License-Identifier: AGPL-3.0-or-later
"""描く・写真の部品の小さい物（検-051）。描く機械、SAM、地図のタイルの元には問い合わせず、偽の答えで。"""

from __future__ import annotations

import base64
import io
import json
import struct
import threading
import time
import zlib

import httpx
import pytest
from PIL import Image

from seed import draw, grow, highlights, origin, sam
from seed.client import TooLarge
from seed.records import Line


def png_bytes(size=(32, 32), colour=(80, 140, 70)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, colour).save(buf, "PNG")
    return buf.getvalue()


def bomb_png(side: int = 30000) -> bytes:
    """頭だけの PNG。画素の数が Pillow の上限の二倍を超える（開くと DecompressionBombError）。"""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    ihdr = struct.pack(">IIBBBBB", side, side, 1, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(b"\0"))
        + chunk(b"IEND", b"")
    )


def finishes(fn, seconds: float = 5.0) -> bool:
    t = threading.Thread(target=fn, daemon=True)
    t.start()
    t.join(seconds)
    return not t.is_alive()


# ---------------------------------------------------------------- highlights の形の速さ


def plant(text: str) -> Line:
    return Line("plants", text, 0.6)


def test_plant_re_same_matches():
    got = highlights.plant_name(
        plant("Pl@ntNet（153402）: ススキ Miscanthus sinensis 0.71、オギ 0.12（モデルの読み、2026-11-05）")
    )
    assert got == ("153402", "ススキ Miscanthus sinensis")
    en = highlights.plant_name(
        plant("Pl@ntNet（a）: Chinese silver grass Miscanthus sinensis 0.71 (model reading, 2026-11-05)")
    )
    assert en == ("a", "Chinese silver grass Miscanthus sinensis")
    assert highlights.plant_name(plant("Pl@ntNet（a）: x   0.5   （モデルの読み、d）")) == ("a", "x")
    assert highlights.plant_name(plant("Pl@ntNet（a）: ススキ")) is None


@pytest.mark.parametrize(
    "text",
    [
        "Pl@ntNet（a）: x" + " " * 65536 + "y",
        "Pl@ntNet（a）: x" + " " * 65536 + "y（モデルの読み、d）",
        "Pl@ntNet（a）: x" + " " * 65536 + "0.5（モデルの読み、d）",
        "Pl@ntNet（a）: " + "1 " * 32768 + "（モデルの読み、d）",
    ],
)
def test_plant_re_long_spaces_are_quick(text):
    t = time.perf_counter()
    highlights.plant_name(plant(text))
    assert time.perf_counter() - t < 0.05


# ---------------------------------------------------------------- 描く: 小さい大きさの印


def test_stamp_small_size_finishes():
    sc = grow.Scene("2026-12", "刈った筋に播いて一か月、ライムギの芽が二列", [], [], 0.45)
    out = {}

    def run():
        out["img"] = draw.stamp(png_bytes(), sc, 1, "ja", "2026-11-26", (64, 64), origin.Fonts(None))

    assert finishes(run)
    assert out["img"].size == (64, 64)


def test_stamp_long_title_is_cut_with_ellipsis():
    sc = grow.Scene("2026-12", "あ" * 400, [], [], 0.45)
    img = draw.stamp(png_bytes(), sc, 1, "ja", "2026-11-26", (1280, 720), origin.Fonts(None))
    assert img.size == (1280, 720)


# ---------------------------------------------------------------- 描く: 戻った絵


def scene_with_prompt() -> grow.Scene:
    sc = grow.Scene("2026-12", "題", [], [], 0.45)
    sc.prompt = "a field"
    return sc


def run_draw(tmp_path, answer: bytes | None = None, body: bytes | None = None):
    out = tmp_path / "grow" / "2026-11-26"
    out.mkdir(parents=True)
    sc = scene_with_prompt()
    (out / grow.svg_name(1, sc)).write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><rect width="16" height="16" fill="#fff"/></svg>',
        encoding="utf-8",
    )

    def handler(req):
        if req.url.path == "/v1/models":
            return httpx.Response(200, json={"data": []})
        if body is not None:
            return httpx.Response(200, content=body, headers={"content-type": "application/json"})
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(answer).decode()}]})

    checked = grow.Checked([sc], [], [])
    return draw.draw(
        checked,
        out,
        "http://127.0.0.1:11445",
        [],
        "ja",
        "2026-11-26",
        tmp_path,
        size=(64, 64),
        transport=httpx.MockTransport(handler),
    )


@pytest.mark.parametrize("answer", [b"not an image", bomb_png()], ids=["not_image", "bomb"])
def test_draw_unreadable_answer_is_an_error_not_a_crash(tmp_path, answer):
    report = run_draw(tmp_path, answer)
    assert report.error is not None and report.error.word == "draw_failed"
    assert report.drawn == []


def test_draw_good_answer_still_drawn(tmp_path):
    report = run_draw(tmp_path, png_bytes((64, 64)))
    assert report.error is None and len(report.drawn) == 1


def test_draw_answer_size_is_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(draw, "MAX_ANSWER_BYTES", 10_000)
    big = json.dumps({"data": [{"b64_json": "A" * 20_000}]}).encode()
    report = run_draw(tmp_path, body=big)
    assert report.error is not None and report.error.word == "draw_failed"


# ---------------------------------------------------------------- grow: negative の座標


def test_negative_with_coordinate_is_dropped():
    from seed.records import Plan

    p = Plan.new("ja", "2026-27 冬", "2026-11-02")
    p.reading = [Line("sow", "刈った筋に、冬は ライムギかエンバク", 0.45)]
    item = {
        "when": "2026-12",
        "title": "題",
        "from": [{"key": "sow", "text": "刈った筋に、冬は ライムギかエンバク"}],
        "see": ["芽"],
        "confidence": 0.4,
        "prompt": "a field in winter",
        "negative": "text, 34.05123 134.25341",
    }
    checked = grow.validate({"scenes": [item]}, p)
    sc = checked.scenes[0]
    assert sc.prompt == "a field in winter" and sc.negative is None
    assert any(k.what == "negative" for k in checked.adjusted)
    item["negative"] = "text, watermark"
    assert grow.validate({"scenes": [item]}, p).scenes[0].negative == "text, watermark"


# ---------------------------------------------------------------- 地図のタイル


@pytest.mark.parametrize("data", [bomb_png(), png_bytes((4096, 4096))], ids=["bomb", "big"])
def test_bad_tile_is_fetch_failed(tmp_path, data):
    tiles = origin.Tiles(tmp_path / "tiles", lambda url: data)
    with pytest.raises(origin.FetchFailed):
        tiles.get(origin.STD, 15, 1, 2)


def test_bad_cached_tile_is_fetch_failed(tmp_path):
    png = tmp_path / "tiles" / origin.STD.id / "15" / "1" / "2.png"
    png.parent.mkdir(parents=True)
    png.write_bytes(bomb_png())
    tiles = origin.Tiles(tmp_path / "tiles", lambda url: pytest.fail("no fetch"))
    with pytest.raises(origin.FetchFailed):
        tiles.get(origin.STD, 15, 1, 2)


def test_good_tile_still_read(tmp_path):
    tiles = origin.Tiles(tmp_path / "tiles", lambda url: png_bytes((256, 256)))
    assert tiles.get(origin.STD, 15, 1, 2).size == (256, 256)


def test_http_fetch_caps_answer_size(monkeypatch):
    monkeypatch.setattr(origin, "MAX_TILE_BYTES", 1000)
    f = origin.HttpFetch(pause=0)
    f.client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * 5000)))
    with pytest.raises(TooLarge):
        f("https://example.invalid/t.png")
    f.client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * 500)))
    assert f("https://example.invalid/t.png") == b"x" * 500
    f.close()


# ---------------------------------------------------------------- SAM


def mask_record(w, h, bounds=None, payload="!x"):
    from meta_sam_parser import SegmentationMask, SegmentationMaskBounds, SegmentationMaskRecord

    b = bounds or (0, 0, w, h)
    return SegmentationMaskRecord(
        order=0,
        object_id="1",
        identity=None,
        revision=0,
        mask=SegmentationMask("one_bit", payload, w, h),
        bounds=SegmentationMaskBounds(*b),
    )


@pytest.mark.parametrize(
    "rec",
    [
        lambda: mask_record(100_000, 100_000),  # 大きすぎる
        lambda: mask_record(4, 4, payload="!bad"),  # 解けない
    ],
)
def test_sam_bad_mask_is_skipped(rec):
    got = sam.records_to_concept("leaf", 10, 8, [rec()])
    assert got.instances == [] and got.coverage == 0.0


def test_sam_unreadable_photo_gives_empty_result(tmp_path, monkeypatch):
    p = tmp_path / "x.jpg"
    p.write_bytes(bomb_png())
    monkeypatch.setattr(sam, "_client", lambda: pytest.fail("no request"))
    got = sam.segment_concepts(p, ["weed"])
    assert got.concepts == {} and got.coverage == {}
