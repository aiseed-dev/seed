# SPDX-License-Identifier: AGPL-3.0-or-later
"""写真と動画を解く（設計書 §5.27 の 22）。預かりのサービス（seed hold）の外の、一つの仕事に一つの過程で。

細工した一枚で解く側が壊されても、その過程は次の仕事を受けない（済んだら終わる）。だから、ほかの人の
写真を見る事も、壊した人の次の写真の答えに混ぜて返す事も出来ない。解く側は網無し、別の利用者、
預かりの置き場が見えない、書ける置き場無し（deploy/hold/seed-hold-decode@.service）。

解く側: ``python -I -m seed.hold.decode``。標準入力から一つの仕事を読み、標準出力に答えて終わる。
systemd の socket（Accept=yes）が起こすと、繋ぎ一つに過程一つで、標準入力と標準出力がその繋ぎになる。
socket が無い所（PC の中のテスト、socket を置く前）は、呼ぶ側が仕事ごとに subprocess で同じ物を起こし、
socketpair の片側を標準入力と標準出力に渡す（繋ぎの形が socket の時と同じになる）。

仕事（呼ぶ側 → 解く側）:
    一行の JSON（UTF-8、改行で終わる、HEAD_MAX バイトまで）と、続く生のバイト ``size`` 個。
        {"kind": "photo" | "video", "size": <生のバイトの数>, "side": <小さくする長い辺の画素>}
    side は写真だけ（SIDE_MIN〜SIDE_MAX、無ければ MAX_SIDE）。動画は頭の VIDEO_HEAD_MAX バイトまで。
    size が上限（写真 PHOTO_MAX、動画 VIDEO_HEAD_MAX）を超えれば、生のバイトを読まずに too_big で断る。

答え（解く側 → 呼ぶ側）:
    一行の JSON と、続く小さくした JPEG のバイト ``jpeg`` 個。その後で繋ぎを閉じる。
        {"ok": true, "format": "jpeg" | "heic" | "mp4", "width": <int|null>, "height": <int|null>,
         "taken": "YYYY-MM-DDTHH:MM:SS" | null, "lat": <float|null>, "lon": <float|null>, "jpeg": <int>}
        {"ok": false, "error": <ERRORS の一つ>}
    width と height は頭に書かれた画素の数（向きを直す前）。taken は EXIF の撮った時刻（その土地の時刻、
    時差の印無し）。lat と lon は EXIF の座標。小さくした JPEG は向きを直してから長辺 side に縮め、EXIF も
    XMP も ICC も付けない。動画は頭が MP4 である事を見るだけで中を解かない（width、height、taken、座標は
    null、jpeg は 0）。

受ける形は、アプリが送る物だけ（JPEG、HEIC、MP4）。頭の数バイトで見て、ほかは not_allowed。
画素の数は、頭を読んだ所（Image.open。画素はまだ解かない）で見て、PIXELS_MAX を超えれば too_many_pixels。

呼ぶ側: ``decode(raw, kind)`` → Decoded か DecodeError。
"""

from __future__ import annotations

import datetime as dt
import json
import socket
import subprocess
import sys
import time
from dataclasses import dataclass

PHOTO_MAX = 12 * 1024 * 1024  # 写真の一枚（server/home.py の PHOTO_MAX と同じ。元のまま、座標入り）
VIDEO_HEAD_MAX = 1024 * 1024  # 動画は頭だけを送る（形を見るのに要るのは ftyp の箱の十数バイト）
HEAD_MAX = 4096  # 仕事と答えの一行の JSON
MAX_SIDE = 1568  # 小さくする長辺の既定（photos.MAX_SIDE と同じ。Claude の画像の長辺の目安）
SIDE_MIN, SIDE_MAX = 16, 4096
QUALITY = 85  # photos.QUALITY と同じ
# 画素の上限。Pillow の Image.MAX_IMAGE_PIXELS（約 8950 万）と同じ値。photos.py は手元の PC の写真なので
# その二倍（Pillow が DecompressionBombError を出す所）まで開くが、ここはメモリを MEMORY_MAX に絞った過程なので、
# 一枚を全部解いても収まる値に。スマートフォンの 5000 万画素は通る。1 億画素を超える撮り方の一枚は、
# たいてい PHOTO_MAX（12 MiB）も超える。
PIXELS_MAX = 89_478_485
JPEG_MAX = 8 * 1024 * 1024  # 答えの小さくした JPEG（長辺 SIDE_MAX でも収まる）
MEMORY_MAX = (
    1024 * 1024 * 1024
)  # 解く側の過程の番地の広さ（RLIMIT_AS）。1200 万画素の HEIC で使うのは約 110 MB
CPU_SECONDS = 20  # 解く側の過程の CPU 時間（RLIMIT_CPU）。超えれば OS が止める
TIMEOUT = 30.0  # 呼ぶ側が待つ時間（繋ぐ、送る、受ける、子が終わるまでの全部）

KINDS = ("photo", "video")
FORMATS = {"photo": ("jpeg", "heic"), "video": ("mp4",)}
# 解く側が断る理由。呼ぶ側は、これに "timeout"（時間切れ）、"broken"（答えの形が壊れている、答えずに終わった）、
# "unavailable"（socket に繋げない、子を起こせない）を足す
ERRORS = ("bad_job", "too_big", "short", "not_allowed", "too_many_pixels", "unreadable")
CALLER_ERRORS = ("timeout", "broken", "unavailable")

HEIC_BRANDS = {b"heic", b"heix", b"heim", b"heis"}  # HEVC の静止画（iPhone、Android の HEIC）
HEIF_GENERIC = {b"mif1", b"msf1"}  # 一般の HEIF。互いに使える印の中に HEIC の印が在る時だけ受ける
VIDEO_BRANDS = {
    b"isom",
    b"iso2",
    b"mp41",
    b"mp42",
    b"avc1",
    b"M4V ",
    b"qt  ",
}  # Android の MP4、iPhone の MOV

# 子に渡す命令。環境変数は渡さない（預かりの鍵や道を子に見せない）
CHILD = [sys.executable, "-I", "-m", "seed.hold.decode"]


# ---------------------------------------------------------------- 呼ぶ側


@dataclass(frozen=True)
class Decoded:
    """解いた答え。"""

    format: str  # "jpeg" | "heic" | "mp4"
    width: int | None  # 頭に書かれた画素の数（向きを直す前）。動画は None
    height: int | None
    taken: dt.datetime | None  # EXIF の撮った時刻（時差の印無し）。動画は None
    lat: float | None  # EXIF の座標。無ければ None
    lon: float | None
    jpeg: bytes  # 小さくした JPEG（EXIF 無し）。動画は b""


class DecodeError(Exception):
    """解けなかった。code は ERRORS か CALLER_ERRORS の一つ。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def decode(
    raw: bytes,
    kind: str,
    *,
    side: int = MAX_SIDE,
    socket_path: str | None = None,
    timeout: float = TIMEOUT,
) -> Decoded:
    """写真（kind="photo"）か動画（kind="video"）を、預かりのサービスの外で解く。

    socket_path が在れば、その unix socket（systemd の seed-hold-decode.socket）に繋ぎ、一つ送って一つ受ける。
    無ければ、仕事ごとに新しい子（CHILD）を起こし、済んだら終わらせる。過程は使い回さない。
    動画は頭の VIDEO_HEAD_MAX バイトだけを送る（長ければ切って送る）。
    断られた・時間切れ・答えが壊れている時は DecodeError。
    """
    if kind not in KINDS or not isinstance(raw, (bytes, bytearray)):
        raise DecodeError("bad_job")
    if kind == "video":
        raw = bytes(raw[:VIDEO_HEAD_MAX])
    elif len(raw) > PHOTO_MAX:
        raise DecodeError("too_big")
    if not (isinstance(side, int) and SIDE_MIN <= side <= SIDE_MAX):
        raise DecodeError("bad_job")
    head = {"kind": kind, "size": len(raw)}
    if kind == "photo":
        head["side"] = side
    job = json.dumps(head).encode() + b"\n" + bytes(raw)
    deadline = time.monotonic() + timeout
    if socket_path:
        got = _over_socket(socket_path, job, deadline)
    else:
        got = _in_child(job, deadline)
    return _parse_answer(got, kind)


def _left(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise DecodeError("timeout")
    return left


def _exchange(sock: socket.socket, job: bytes, deadline: float) -> bytes:
    """仕事を送り、書く側を閉じ、答えを繋ぎが閉じるまで受ける。受ける量は答えの上限まで。"""
    try:
        sock.settimeout(_left(deadline))
        try:
            sock.sendall(job)
            sock.shutdown(socket.SHUT_WR)
        except (BrokenPipeError, ConnectionResetError):
            pass  # 解く側が先に断って閉じた。断りの答えは受ける側に残っている
        cap = HEAD_MAX + 1 + JPEG_MAX
        parts: list[bytes] = []
        n = 0
        while True:
            sock.settimeout(_left(deadline))
            chunk = sock.recv(65536)
            if not chunk:
                break
            n += len(chunk)
            if n > cap:
                raise DecodeError("broken")
            parts.append(chunk)
        return b"".join(parts)
    except TimeoutError:
        raise DecodeError("timeout") from None
    except ConnectionResetError:
        raise DecodeError("broken") from None


def _over_socket(path: str, job: bytes, deadline: float) -> bytes:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(_left(deadline))
        try:
            sock.connect(path)
        except TimeoutError:
            raise DecodeError("timeout") from None
        except OSError:
            raise DecodeError("unavailable") from None
        return _exchange(sock, job, deadline)


def _in_child(job: bytes, deadline: float) -> bytes:
    """仕事一つに子一つ。子の標準入力と標準出力は socketpair の片側（socket の Accept=yes と同じ形）。"""
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        try:
            proc = subprocess.Popen(
                CHILD,
                stdin=theirs,
                stdout=theirs,
                stderr=subprocess.DEVNULL,
                env={},
                cwd="/",
                close_fds=True,
            )
        except OSError:
            raise DecodeError("unavailable") from None
        theirs.close()  # 子だけが持つ。子が終われば、こちらに繋ぎの終わりが届く
        try:
            got = _exchange(ours, job, deadline)
            try:
                proc.wait(timeout=_left(deadline))
            except subprocess.TimeoutExpired:
                raise DecodeError("timeout") from None
            return got
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
    finally:
        ours.close()
        theirs.close()


def _parse_answer(got: bytes, kind: str) -> Decoded:
    """答えの形を確かめる。少しでも違えば broken。"""
    line, sep, rest = got.partition(b"\n")
    if not sep or len(line) > HEAD_MAX:
        raise DecodeError("broken")
    try:
        ans = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise DecodeError("broken") from None
    if not isinstance(ans, dict) or not isinstance(ans.get("ok"), bool):
        raise DecodeError("broken")
    if not ans["ok"]:
        if ans.get("error") in ERRORS and not rest:
            raise DecodeError(ans["error"])
        raise DecodeError("broken")
    fmt = ans.get("format")
    size = ans.get("jpeg")
    if fmt not in FORMATS[kind] or type(size) is not int or not 0 <= size <= JPEG_MAX or len(rest) != size:
        raise DecodeError("broken")
    width, height = ans.get("width"), ans.get("height")
    lat, lon = ans.get("lat"), ans.get("lon")
    taken = ans.get("taken")
    if kind == "video":
        if (
            size
            or width is not None
            or height is not None
            or taken is not None
            or lat is not None
            or lon is not None
        ):
            raise DecodeError("broken")
        return Decoded(fmt, None, None, None, None, None, b"")
    if not rest.startswith(b"\xff\xd8\xff"):
        raise DecodeError("broken")
    for v in (width, height):
        if type(v) is not int or not 0 < v or v > PIXELS_MAX:
            raise DecodeError("broken")
    if width * height > PIXELS_MAX:
        raise DecodeError("broken")
    if (lat is None) != (lon is None):
        raise DecodeError("broken")
    if lat is not None:
        if not all(type(v) in (int, float) for v in (lat, lon)) or not (
            -90 <= lat <= 90 and -180 <= lon <= 180
        ):
            raise DecodeError("broken")
        lat, lon = float(lat), float(lon)
    when = None
    if taken is not None:
        try:
            when = dt.datetime.strptime(taken, "%Y-%m-%dT%H:%M:%S")
        except (TypeError, ValueError):
            raise DecodeError("broken") from None
    return Decoded(fmt, width, height, when, lat, lon, rest)


# ---------------------------------------------------------------- 解く側（子の過程の中）


class _Refuse(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _cap(resource, which: int, soft: int, hard: int) -> None:
    """上限を掛ける。受け継いだ hard より上には上げられないので、今の hard との小さい方にする（落ちない）。"""
    _, now_hard = resource.getrlimit(which)
    if now_hard != resource.RLIM_INFINITY:
        hard = min(hard, now_hard)
        soft = min(soft, hard)
    resource.setrlimit(which, (soft, hard))


def _limit() -> None:
    """この過程の資源の上限。仕事を読む前に掛ける（壊される前に）。

    systemd の LimitCPU= などで、受け継いだ上限（hard）がもっと低い時は、その低い方を保つ。
    """
    import resource

    _cap(resource, resource.RLIMIT_AS, MEMORY_MAX, MEMORY_MAX)
    _cap(resource, resource.RLIMIT_CPU, CPU_SECONDS, CPU_SECONDS + 1)
    _cap(resource, resource.RLIMIT_FSIZE, 0, 0)  # 普通のファイルに書けない（繋ぎへの書き込みは数えない）


def _read_job(inp) -> tuple[str, int, bytes]:
    line = inp.readline(HEAD_MAX + 1)
    if not line.endswith(b"\n"):
        raise _Refuse("bad_job")
    try:
        head = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _Refuse("bad_job") from None
    if not isinstance(head, dict):
        raise _Refuse("bad_job")
    kind, size, side = head.get("kind"), head.get("size"), head.get("side", MAX_SIDE)
    if kind not in KINDS or type(size) is not int or size < 0:
        raise _Refuse("bad_job")
    if type(side) is not int or not SIDE_MIN <= side <= SIDE_MAX:
        raise _Refuse("bad_job")
    if size > (PHOTO_MAX if kind == "photo" else VIDEO_HEAD_MAX):
        raise _Refuse("too_big")  # 生のバイトは読まない
    raw = inp.read(size)
    if len(raw) != size:
        raise _Refuse("short")
    return kind, side, raw


def sniff(raw: bytes) -> str | None:
    """頭の数バイトで形を見る。"jpeg"、"heic"、"mp4" か None（受けない形）。"""
    if raw[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if len(raw) < 16 or raw[4:8] != b"ftyp":
        return None
    box = int.from_bytes(raw[0:4], "big")
    if box < 16 or box > len(raw) or box % 4:
        return None
    major = raw[8:12]
    compat = {raw[i : i + 4] for i in range(16, box, 4)}
    if major in HEIC_BRANDS or (major in HEIF_GENERIC and compat & HEIC_BRANDS):
        return "heic"
    if major in VIDEO_BRANDS:
        return "mp4"
    return None


def _photo(fmt: str, raw: bytes, side: int) -> tuple[dict, bytes]:
    import io
    import warnings

    from PIL import ExifTags, Image, ImageOps

    from .. import photos

    warnings.simplefilter("ignore", Image.DecompressionBombWarning)  # 上限は下で自分で見る
    if fmt == "heic":
        import pillow_heif

        pillow_heif.register_heif_opener()
    try:
        img = Image.open(io.BytesIO(raw), formats=["HEIF" if fmt == "heic" else "JPEG"])
    except Image.DecompressionBombError:
        raise _Refuse("too_many_pixels") from None
    except Exception:  # noqa: BLE001  細工した頭で部品が出す誤りは種類を問わず読めない物に
        raise _Refuse("unreadable") from None
    width, height = img.size
    if width <= 0 or height <= 0:
        raise _Refuse("unreadable")
    if width * height > PIXELS_MAX:
        raise _Refuse("too_many_pixels")  # 頭を読んだ所。画素はまだ解いていない
    try:
        exif = img.getexif()
        gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
        lat = lon = None
        if gps.get(2) and gps.get(4):  # photos.exif_info と同じ読み方
            lat = photos._degrees(gps[2], gps.get(1, "N"))
            lon = photos._degrees(gps[4], gps.get(3, "E"))
            if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
                lat = lon = None
        taken = photos._taken(exif)
        if fmt == "jpeg":
            img.draft("RGB", (side, side))  # JPEG は縮めながら解く（メモリを使わない）
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        img.thumbnail((side, side), Image.Resampling.LANCZOS)
        clean = Image.new(img.mode, img.size)  # 元の info（EXIF、XMP、ICC）を持ち越さない
        clean.paste(img)
        buf = io.BytesIO()
        clean.save(buf, "JPEG", quality=QUALITY, optimize=True)
    except _Refuse:
        raise
    except Exception:  # noqa: BLE001  解く途中の誤り（壊れた中身、メモリの上限）
        raise _Refuse("unreadable") from None
    jpeg = buf.getvalue()
    if len(jpeg) > JPEG_MAX:
        raise _Refuse("unreadable")
    ans = {
        "ok": True,
        "format": fmt,
        "width": width,
        "height": height,
        "taken": taken.strftime("%Y-%m-%dT%H:%M:%S") if taken else None,
        "lat": lat,
        "lon": lon,
        "jpeg": len(jpeg),
    }
    return ans, jpeg


def work(kind: str, side: int, raw: bytes) -> tuple[dict, bytes]:
    """一つの仕事を解く（子の過程の中で呼ぶ）。断る時は _Refuse。"""
    fmt = sniff(raw)
    if fmt is None or fmt not in FORMATS[kind]:
        raise _Refuse("not_allowed")
    if kind == "video":
        empty = {"width": None, "height": None, "taken": None, "lat": None, "lon": None}
        return {"ok": True, "format": fmt, **empty, "jpeg": 0}, b""
    return _photo(fmt, raw, side)


def main() -> int:
    """解く側。標準入力の仕事を一つ解き、標準出力に答えて終わる。"""
    sys.dont_write_bytecode = True
    _limit()
    out = sys.stdout.buffer
    body = b""
    try:
        kind, side, raw = _read_job(sys.stdin.buffer)
        ans, body = work(kind, side, raw)
    except _Refuse as e:
        ans, body = {"ok": False, "error": e.code}, b""
    except Exception:  # noqa: BLE001  思わない誤りも、断りとして答える
        ans, body = {"ok": False, "error": "unreadable"}, b""
    out.write(json.dumps(ans).encode() + b"\n")
    out.write(body)
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
