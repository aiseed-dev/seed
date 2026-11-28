# SPDX-License-Identifier: AGPL-3.0-or-later
"""写真と動画を解く（hold/decode.py、設計書 §5.27 の 22）。一つの仕事に一つの過程、受ける形、上限、壊れた答え。"""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import select
import shutil
import socketserver
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest
from PIL import ExifTags, Image

from seed import photos
from seed.hold import decode as D

SOCK_DIR = Path("/var/tmp/seed-hold-D")
WHEN = dt.datetime(2026, 11, 2, 9, 30, 15)


def _jpeg(color=(200, 30, 30), size=(640, 480), lat=None, lon=None, when=None, orientation=None) -> bytes:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    exif = Image.Exif()
    if orientation:
        exif[ExifTags.Base.Orientation] = orientation
    img.save(buf, "JPEG", quality=90, exif=exif)
    data = buf.getvalue()
    if lat is not None:
        data = photos.stamp(data, lat, lon, when)
    return data


def _heic(color=(30, 30, 200), size=(320, 240), when=None) -> bytes:
    import pillow_heif

    pillow_heif.register_heif_opener()
    img = Image.new("RGB", size, color)
    exif = Image.Exif()
    if when:
        exif[ExifTags.Base.DateTime] = when.strftime("%Y:%m:%d %H:%M:%S")
    buf = io.BytesIO()
    img.save(buf, "HEIF", quality=80, exif=exif.tobytes())
    return buf.getvalue()


def _mp4_head(brand=b"isom") -> bytes:
    ftyp = b"ftyp" + brand + b"\x00\x00\x02\x00" + b"isomiso2avc1mp41"
    box = len(ftyp) + 4
    return box.to_bytes(4, "big") + ftyp + b"\x00\x00\x00\x08free" + b"\x00\x00\x00\x10mdat" + b"\x00" * 8


def _color(jpeg: bytes) -> tuple:
    with Image.open(io.BytesIO(jpeg)) as img:
        return img.convert("RGB").resize((1, 1)).getpixel((0, 0))


def _child_raw(job: bytes, close: bool = True, timeout: float = 30) -> tuple[dict, bytes]:
    """子（python -I -m seed.hold.decode）に生の仕事を渡し、答えを返す。close=False なら書く側を閉じずに待つ。"""
    proc = subprocess.Popen(
        D.CHILD, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={}
    )
    try:
        proc.stdin.write(job)
        proc.stdin.flush()
        if close:
            proc.stdin.close()
        out = b""
        end = time.monotonic() + timeout
        fd = proc.stdout.fileno()
        while True:  # 答えを繋ぎが閉じるまで（close=False の時は一行まで）。時間の上限で止める
            left = end - time.monotonic()
            assert left > 0, "子が答えない"
            ready, _, _ = select.select([fd], [], [], left)
            assert ready, "子が答えない"
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            out += chunk
            if not close and b"\n" in out:
                break
        rest = b""
        line, _, body = (out + rest).partition(b"\n")
        return json.loads(line), body
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        for f in (proc.stdin, proc.stdout, proc.stderr):
            if f and not f.closed:
                f.close()


# ---------------------------------------------------------------- 受ける形と答え


def test_jpeg_answer_has_coords_time_and_shrunk_jpeg_without_exif():
    raw = _jpeg(size=(3000, 2000), lat=33.8, lon=130.5, when=WHEN)
    got = D.decode(raw, "photo", side=800)
    assert got.format == "jpeg"
    assert (got.width, got.height) == (3000, 2000)
    assert got.taken == WHEN
    assert got.lat == pytest.approx(33.8, abs=1e-5)
    assert got.lon == pytest.approx(130.5, abs=1e-5)
    with Image.open(io.BytesIO(got.jpeg)) as img:
        assert img.format == "JPEG"
        assert max(img.size) == 800
        assert not img.getexif()
        assert "exif" not in img.info and "xmp" not in img.info and "icc_profile" not in img.info
    assert b"Exif\x00\x00" not in got.jpeg
    assert _color(got.jpeg)[0] > 150


def test_jpeg_orientation_is_baked_and_dropped():
    raw = _jpeg(size=(400, 200), orientation=6)  # 90 度回す印
    got = D.decode(raw, "photo")
    assert (got.width, got.height) == (400, 200)  # 頭に書かれた形（向きを直す前）
    with Image.open(io.BytesIO(got.jpeg)) as img:
        assert img.size == (200, 400)
        assert not img.getexif()


def test_heic_is_read():
    got = D.decode(_heic(when=WHEN), "photo")
    assert got.format == "heic"
    assert (got.width, got.height) == (320, 240)
    assert got.taken == WHEN
    assert got.lat is None and got.lon is None
    assert _color(got.jpeg)[2] > 150


def test_mp4_head_is_only_checked():
    got = D.decode(_mp4_head(), "video")
    assert got == D.Decoded("mp4", None, None, None, None, None, b"")
    assert D.decode(_mp4_head(b"qt  "), "video").format == "mp4"


def test_video_sends_only_the_head(monkeypatch):
    sent = []
    real = D._exchange
    monkeypatch.setattr(D, "_exchange", lambda s, job, dl: sent.append(len(job)) or real(s, job, dl))
    D.decode(_mp4_head() + b"\x00" * (D.VIDEO_HEAD_MAX + 5000), "video")
    assert sent[0] < D.VIDEO_HEAD_MAX + 100


@pytest.mark.parametrize(
    "raw,kind",
    [
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, "photo"),
        (b"GIF89a" + b"\x00" * 64, "photo"),
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "photo"),
        (b"", "photo"),
        (_mp4_head(), "photo"),  # 動画を写真として
        (_jpeg(), "video"),  # 写真を動画として
        (_mp4_head(b"avif"), "photo"),  # HEIF の箱でも HEIC でない物
        (_mp4_head(b"M4A "), "video"),  # 音だけの物
    ],
)
def test_other_forms_are_refused(raw, kind):
    with pytest.raises(D.DecodeError) as e:
        D.decode(raw, kind)
    assert e.value.code == "not_allowed"


def test_sniff():
    assert D.sniff(_jpeg()) == "jpeg"
    assert D.sniff(_heic()) == "heic"
    assert D.sniff(_mp4_head()) == "mp4"
    assert D.sniff(b"\x00\x00\x00\x0cftypheic") is None  # 箱が短い
    assert D.sniff(b"\x00\x00\x10\x00ftypheic\x00\x00\x00\x00") is None  # 箱が中身より長い


def test_broken_jpeg_is_unreadable():
    with pytest.raises(D.DecodeError) as e:
        D.decode(b"\xff\xd8\xff\xe0" + b"\x13" * 500, "photo")
    assert e.value.code == "unreadable"


# ---------------------------------------------------------------- 画素の数（頭だけで断る）


def _jpeg_claiming(w: int, h: int) -> bytes:
    """小さな JPEG の SOF の幅と高さだけを書き替えた物。画素を解けば壊れているので、断りが unreadable なら頭で断っていない。"""
    data = bytearray(_jpeg(size=(16, 16)))
    i = data.index(b"\xff\xc0")
    data[i + 5 : i + 7] = h.to_bytes(2, "big")
    data[i + 7 : i + 9] = w.to_bytes(2, "big")
    return bytes(data)


def _heic_claiming(w: int, h: int) -> bytes:
    data = bytearray(_heic(size=(64, 64)))
    i = data.index(b"ispe")
    data[i + 8 : i + 12] = w.to_bytes(4, "big")
    data[i + 12 : i + 16] = h.to_bytes(4, "big")
    return bytes(data)


@pytest.mark.parametrize(
    "raw",
    [
        _jpeg_claiming(10000, 10000),  # 1 億画素（上限と Pillow の二倍の間。Pillow は警告だけ）
        _jpeg_claiming(60000, 60000),  # Pillow も断る大きさ
        _heic_claiming(12000, 9000),
    ],
)
def test_too_many_pixels_refused_at_the_head(raw):
    with pytest.raises(D.DecodeError) as e:
        D.decode(raw, "photo")
    assert e.value.code == "too_many_pixels"


def test_pixels_just_under_limit_reach_decoding():
    # 上限より少ない画素は頭では断らず、解きに進む（中身が足りないので、解けても解けなくても良い）
    try:
        got = D.decode(_jpeg_claiming(9000, 9000), "photo")
    except D.DecodeError as e:
        assert e.code != "too_many_pixels"
    else:
        assert (got.width, got.height) == (9000, 9000)


# ---------------------------------------------------------------- 大きさの上限


def test_photo_too_big_refused_before_sending(monkeypatch):
    called = []
    monkeypatch.setattr(D, "_in_child", lambda *a: called.append(1))
    with pytest.raises(D.DecodeError) as e:
        D.decode(b"\xff\xd8\xff" + b"\x00" * D.PHOTO_MAX, "photo")
    assert e.value.code == "too_big"
    assert not called


def test_child_refuses_too_big_without_reading_on():
    # 頭だけを送り、書く側は閉じない。子が生のバイトを読もうとすれば、ここで止まる
    head = json.dumps({"kind": "photo", "size": D.PHOTO_MAX + 1}).encode() + b"\n"
    ans, body = _child_raw(head, close=False, timeout=20)
    assert ans == {"ok": False, "error": "too_big"}
    assert body == b""
    head = json.dumps({"kind": "video", "size": D.VIDEO_HEAD_MAX + 1}).encode() + b"\n"
    assert _child_raw(head, close=False, timeout=20)[0]["error"] == "too_big"


@pytest.mark.parametrize(
    "job,code",
    [
        (b"not json\n", "bad_job"),
        (b"[1, 2]\n", "bad_job"),
        (b'{"kind": "audio", "size": 1}\nx', "bad_job"),
        (b'{"kind": "photo", "size": -1}\n', "bad_job"),
        (b'{"kind": "photo", "size": 1, "side": 99999}\nx', "bad_job"),
        (b"{" + b" " * (D.HEAD_MAX + 10), "bad_job"),  # 改行の無い長い頭
        (b'{"kind": "photo", "size": 100}\nshort', "short"),
    ],
)
def test_child_refuses_bad_jobs(job, code):
    assert _child_raw(job)[0] == {"ok": False, "error": code}


def test_bad_side_refused_by_caller():
    with pytest.raises(D.DecodeError) as e:
        D.decode(_jpeg(), "photo", side=0)
    assert e.value.code == "bad_job"
    with pytest.raises(D.DecodeError):
        D.decode(_jpeg(), "audio")


# ---------------------------------------------------------------- 一つの仕事に一つの過程


@pytest.fixture
def spawned(monkeypatch):
    """subprocess の道で起こした子を記録する。"""
    procs = []
    real = subprocess.Popen

    def popen(*a, **k):
        p = real(*a, **k)
        procs.append((p, k))
        return p

    monkeypatch.setattr(D.subprocess, "Popen", popen)
    return procs


def test_each_job_runs_in_its_own_process_and_ends(spawned):
    first = _jpeg(color=(220, 20, 20), lat=33.8, lon=130.5, when=WHEN)
    second = _jpeg(color=(20, 20, 220))
    a = D.decode(first, "photo")
    b = D.decode(second, "photo")
    assert len(spawned) == 2
    (pa, ka), (pb, kb) = spawned
    assert pa.pid != pb.pid
    assert pa.returncode is not None and pb.returncode is not None  # 済んだら終わっている
    assert ka["env"] == {} and kb["env"] == {}  # 預かりの環境変数（鍵、道）を子に渡さない
    assert a.lat is not None and _color(a.jpeg)[0] > 150
    # 二つ目の答えに、一つ目の中身（色、座標、時刻、大きさ）が入らない
    assert b.lat is None and b.lon is None and b.taken is None
    assert _color(b.jpeg)[2] > 150 and _color(b.jpeg)[0] < 100
    assert a.jpeg not in b.jpeg


def test_child_sets_resource_limits():
    code = (
        "import resource; from seed.hold import decode as D; D._limit();"
        "print(resource.getrlimit(resource.RLIMIT_AS)[0], resource.getrlimit(resource.RLIMIT_CPU)[0],"
        " resource.getrlimit(resource.RLIMIT_FSIZE)[0]);"
        "\ntry:\n    bytearray(2 * 1024 ** 3)\nexcept MemoryError:\n    print('memory')"
    )
    out = subprocess.run(
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60, cwd="/", check=False
    )
    a, c, f = out.stdout.split()[:3]
    assert int(a) == D.MEMORY_MAX and int(c) == D.CPU_SECONDS and int(f) == 0
    assert "memory" in out.stdout


def test_hanging_child_times_out_and_is_killed(monkeypatch, spawned):
    monkeypatch.setattr(D, "CHILD", [sys.executable, "-c", "import time; time.sleep(60)"])
    t = time.monotonic()
    with pytest.raises(D.DecodeError) as e:
        D.decode(_jpeg(), "photo", timeout=1.5)
    assert e.value.code == "timeout"
    assert time.monotonic() - t < 10
    assert spawned[0][0].returncode is not None


@pytest.mark.parametrize(
    "out",
    [
        b"garbage",
        b"not json\n",
        b'{"ok": true, "format": "png", "width": 1, "height": 1, "taken": null, "lat": null, "lon": null, "jpeg": 0}\n',
        b'{"ok": true, "format": "jpeg", "width": 1, "height": 1, "taken": null, "lat": null, "lon": null, "jpeg": 10}\nabc',
        b'{"ok": true, "format": "jpeg", "width": 1, "height": 1, "taken": null, "lat": null, "lon": null, "jpeg": 3}\nabc',
        b'{"ok": true, "format": "jpeg", "width": 1, "height": 1, "taken": null, "lat": 91, "lon": 0, "jpeg": 3}\n\xff\xd8\xff',
        b'{"ok": true, "format": "jpeg", "width": 1, "height": 1, "taken": "yesterday", "lat": null, "lon": null, "jpeg": 3}\n\xff\xd8\xff',
        b'{"ok": true, "format": "jpeg", "width": 100000, "height": 100000, "taken": null, "lat": null, "lon": null, "jpeg": 3}\n\xff\xd8\xff',
        b'{"ok": false, "error": "something else"}\n',
        b'{"ok": false, "error": "too_big"}\nextra',
        b"",
    ],
)
def test_broken_answer(monkeypatch, out):
    script = f"import sys; sys.stdout.buffer.write({out!r}); sys.stdout.flush()"
    monkeypatch.setattr(D, "CHILD", [sys.executable, "-c", script])
    with pytest.raises(D.DecodeError) as e:
        D.decode(_jpeg(), "photo")
    assert e.value.code == "broken"


def test_video_answer_with_jpeg_is_broken(monkeypatch):
    out = b'{"ok": true, "format": "mp4", "width": null, "height": null, "taken": null, "lat": null, "lon": null, "jpeg": 3}\n\xff\xd8\xff'
    monkeypatch.setattr(D, "CHILD", [sys.executable, "-c", f"import sys; sys.stdout.buffer.write({out!r})"])
    with pytest.raises(D.DecodeError) as e:
        D.decode(_mp4_head(), "video")
    assert e.value.code == "broken"


def test_endless_answer_is_cut(monkeypatch):
    script = "import sys\nwhile True: sys.stdout.buffer.write(b'x' * 65536)"
    monkeypatch.setattr(D, "CHILD", [sys.executable, "-c", script])
    with pytest.raises(D.DecodeError) as e:
        D.decode(_jpeg(), "photo", timeout=20)
    assert e.value.code == "broken"


def test_child_cannot_start(monkeypatch):
    monkeypatch.setattr(D, "CHILD", ["/nonexistent/python"])
    with pytest.raises(D.DecodeError) as e:
        D.decode(_jpeg(), "photo")
    assert e.value.code == "unavailable"


# ---------------------------------------------------------------- socket の道（systemd の Accept=yes の代わり）


class _Spawner(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


@pytest.fixture
def sock_path():
    SOCK_DIR.mkdir(parents=True, exist_ok=True)
    d = SOCK_DIR / uuid.uuid4().hex[:12]
    d.mkdir(mode=0o700)
    yield d / "decode.sock"
    shutil.rmtree(d, ignore_errors=True)
    try:
        SOCK_DIR.rmdir()
    except OSError:
        pass


def _serve(path: Path, handle):
    class H(socketserver.BaseRequestHandler):
        def handle(self):
            handle(self.request)

    srv = _Spawner(str(path), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv


def test_socket_each_connection_gets_new_process(sock_path):
    pids = []

    def accept(conn):
        # 繋ぎ一つに子一つ。標準入力と標準出力が繋ぎ（systemd の Accept=yes と同じ）
        p = subprocess.Popen(
            D.CHILD, stdin=conn.fileno(), stdout=conn.fileno(), stderr=subprocess.DEVNULL, env={}
        )
        pids.append(p.pid)
        p.wait(timeout=60)

    srv = _serve(sock_path, accept)
    try:
        a = D.decode(
            _jpeg(color=(220, 20, 20), lat=33.8, lon=130.5, when=WHEN), "photo", socket_path=str(sock_path)
        )
        b = D.decode(_heic(color=(20, 20, 220)), "photo", socket_path=str(sock_path))
        v = D.decode(_mp4_head(), "video", socket_path=str(sock_path))
    finally:
        srv.shutdown()
        srv.server_close()
    assert len(set(pids)) == 3
    assert a.format == "jpeg" and a.taken == WHEN and a.lat is not None
    assert b.format == "heic" and b.lat is None and b.taken is None
    assert _color(b.jpeg)[2] > 150 and _color(b.jpeg)[0] < 100
    assert v.format == "mp4"


def test_socket_refusal_comes_back(sock_path):
    def accept(conn):
        p = subprocess.Popen(
            D.CHILD, stdin=conn.fileno(), stdout=conn.fileno(), stderr=subprocess.DEVNULL, env={}
        )
        p.wait(timeout=60)

    srv = _serve(sock_path, accept)
    try:
        with pytest.raises(D.DecodeError) as e:
            D.decode(b"GIF89a" + b"\x00" * 64, "photo", socket_path=str(sock_path))
    finally:
        srv.shutdown()
        srv.server_close()
    assert e.value.code == "not_allowed"


def test_socket_silent_receiver_times_out(sock_path):
    stop = threading.Event()
    srv = _serve(sock_path, lambda conn: stop.wait(30))
    try:
        t = time.monotonic()
        with pytest.raises(D.DecodeError) as e:
            D.decode(_jpeg(), "photo", socket_path=str(sock_path), timeout=1.0)
        assert e.value.code == "timeout"
        assert time.monotonic() - t < 10
    finally:
        stop.set()
        srv.shutdown()
        srv.server_close()


def test_socket_broken_answer(sock_path):
    def accept(conn):
        conn.recv(65536)
        conn.sendall(b'{"ok": true}\n')

    srv = _serve(sock_path, accept)
    try:
        with pytest.raises(D.DecodeError) as e:
            D.decode(_jpeg(), "photo", socket_path=str(sock_path))
    finally:
        srv.shutdown()
        srv.server_close()
    assert e.value.code == "broken"


def test_socket_missing_is_unavailable(sock_path):
    with pytest.raises(D.DecodeError) as e:
        D.decode(_jpeg(), "photo", socket_path=str(sock_path))
    assert e.value.code == "unavailable"


def test_module_does_not_import_server_main():
    code = (
        "import sys; import seed.hold.decode; print('seed.server.main' in sys.modules, 'PIL' in sys.modules)"
    )
    out = subprocess.run(
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60, cwd="/", check=False
    )
    assert out.stdout.split() == ["False", "False"]  # 呼ぶ側（seed hold）は画像の部品も読み込まない


def test_child_env_is_empty_even_when_parent_has_secrets(monkeypatch, spawned):
    monkeypatch.setenv("SEED_HOLD_SECRET_FOR_TEST", "x")
    D.decode(_jpeg(), "photo")
    assert spawned[0][1]["env"] == {}
    assert os.environ.get("SEED_HOLD_SECRET_FOR_TEST") == "x"
