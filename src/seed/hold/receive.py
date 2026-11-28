# SPDX-License-Identifier: AGPL-3.0-or-later
"""受け口（設計書 §5.27 の 20、21、23、24、26、27）。写真と言葉から観察を作り、動画を塊で受ける。

- 人のフォルダーは ctx.people.folder(id) だけで引く（20）。中の道は決め打ち（21。seed.toml の道の項も
  plugins/ も読まない）。中のフォルダーが link なら書かずに断る。
- 写真は seed.hold.decode.decode で、預かりのサービスの外で解く（22）。この過程の中では写真を開かない
  （photos.import_photos、observation_for、exif_info は Pillow で開くので使わない）。時刻、座標、小さくした物は
  Decoded から。元のバイトはそのまま置く。
- 置き方は家のサーバー（server/home.py の store、photos.import_photos、observation_for）と同じ道の形:
  photos/<日>/<時刻>.<拡張子>（同じ秒は -1、-2。同じ中身が在れば、それを使う）と observations/<日>-<時刻>.md。
  拡張子は形から（JPEG は .jpg、HEIC は .heic。元のまま置くので JPEG に直さない）。
  小さくした物（長辺 1568、EXIF 無し）は small/<日>/<時刻>.jpg（photos/ と同じ名で拡張子だけ .jpg）。
  MCP の写真を返す道具がこれを返す（その時も写真を開かずに済む）。
- 観察は写真と本人の言葉だけ。読みは呼ばない（24）。
- 盤に書き切って（fsync）から、書いた物を読み直した sha256 を答える（26）。
- 置ける量は People.can_store で見る（23）。一時の物は settings.tmp_dir の下。
- 動画（27）: 100 MB より小さい塊で受ける。upload の名はサーバーが作る。途中の塊は tmp_dir/video/<人の id>/ に置き、
  置ける量に数え、一日で消す。done で全体の sha256 を見て、頭だけを解いて形を見て、videos/<日>/<時刻>.mp4 と
  同じ名の .json（受けた時）に置く（家のサーバーの /api/video と同じ形。動画は観察を作らない）。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import stat
import threading
import time
from pathlib import Path

from .. import lang
from .. import records as R
from ..photos import PhotoInfo, location
from . import decode as D

PHOTOS_MAX = 10  # 一度に送れる写真の数
PHOTO_MAX = D.PHOTO_MAX  # 一枚（元のまま、座標入り）。12 MiB
PHOTOS_TOTAL_MAX = 60 * 1024 * 1024  # 一度の全体（家のサーバーと同じ）
RECORD_MAX = 64 * 1024  # 本人の言葉の欄
SUFFIX = {"jpeg": ".jpg", "heic": ".heic"}
SMALL = "small"

CHUNK_MAX = 100_000_000 - 1  # 動画の塊（100 MB より小さい。Cloudflare の本文の上限の下）
VIDEO_MAX = 2 * 1024 * 1024 * 1024  # 動画の一本（家のサーバーと同じ）
CHUNKS_MAX = VIDEO_MAX // (1024 * 1024) + 1  # 塊の番号の上限（1 MiB の塊でも足りる数）
UPLOADS_MAX = 4  # 一人が同時に持てる途中の動画
UPLOAD_LIFE = 86400.0  # 途中の塊を消すまで（秒）
SHA_RE = re.compile(r"^[0-9a-f]{64}\Z")
UPLOAD_RE = re.compile(r"^[0-9a-f]{32}\Z")
COPY = 1024 * 1024


class ReceiveError(Exception):
    """受けを断る。status は HTTP の数、error は短い語、detail は使う人に出す一文。"""

    def __init__(self, status: int, error: str, detail: str = "") -> None:
        super().__init__(error)
        self.status = status
        self.error = error
        self.detail = detail


STORE_TEXT = "今、書き込めません。少し待ってから、もう一度送ってください。"
FULL_TEXT = {
    "quota": "預かれる量を超えます。古い物を持ち出してから消すか、預かる人に相談してください。",
    "disk": "今、預かりの置き場が一杯です。少し待ってから、もう一度送ってください。",
}


def _full(why: str | None) -> None:
    if why:
        raise ReceiveError(507, why, FULL_TEXT[why])


def small_path(rel: str) -> str:
    """photos/<日>/<名>.<拡張子> の小さくした物の道（small/<日>/<名>.<拡張子>.jpg）。フォルダーからの相対。

    元の拡張子を名に残す（同じ秒の JPEG と HEIC の写しの名がぶつからない。検-091 の 3）。
    """
    p = Path(rel)
    if len(p.parts) < 2 or p.parts[0] != "photos":
        raise ValueError("photos/ の下の道でない")
    return Path(SMALL, *p.parts[1:-1], p.name + ".jpg").as_posix()


def where_of(data: dict) -> dict:
    """動画の始めに来た、撮った時と所（taken "YYYY-MM-DDTHH:MM:SS"、lat、lon）。形が違う物は捨てる。

    家のサーバーの where_of（server/home.py）と同じ考え。座標は有限で、緯度 ±90、経度 ±180 の時だけ。
    """
    out: dict = {}
    taken = data.get("taken")
    if isinstance(taken, str) and len(taken) <= 40:
        try:
            out["taken"] = dt.datetime.fromisoformat(taken).replace(tzinfo=None).isoformat(timespec="seconds")
        except ValueError:
            pass
    lat, lon = data.get("lat"), data.get("lon")
    ok = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (lat, lon))
    if ok and math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180:
        out["lat"], out["lon"] = float(lat), float(lon)
    return out


# ---------------------------------------------------------------- 盤に書く


def _subdir(folder: Path, *parts: str, made: list[Path] | None = None) -> Path:
    """フォルダーの中の dir を一つずつ作る（700）。途中が link か dir でなければ断る（外へ書かない）。

    人の根（folder）は作らない。根が無ければ os.mkdir が FileNotFoundError を出す（消した後に届いた受けで
    people/<id>/ をまた作らない）。made を渡せば、作った dir をそこに足す（断る時に消すため）。
    """
    d = folder
    for part in parts:
        d = d / part
        try:
            st = os.lstat(d)
        except FileNotFoundError:
            try:
                os.mkdir(d, 0o700)  # parents を作らない
                _fsync_dir(d.parent)  # 新しい項を親に書き切る（検-098 の 9）
                if made is not None:
                    made.append(d)
            except FileExistsError:
                pass
            st = os.lstat(d)
        if not stat.S_ISDIR(st.st_mode):
            raise ReceiveError(409, "folder", "フォルダーの形が違います。預かる人に知らせてください。")
    return d


def _fsync_dir(d: Path) -> None:
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _tmp_file(tmp_dir: Path, data: bytes) -> Path:
    """tmp_dir に新しいファイルを書き切って（fsync）道を返す。許可 600。"""
    tmp = tmp_dir / f"recv-{secrets.token_hex(12)}.part"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return tmp


def _sha_of(path: Path) -> tuple[str, int]:
    """盤のファイルの sha256 と大きさ（link は辿らない）。"""
    h = hashlib.sha256()
    n = 0
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as f:
        while chunk := f.read(COPY):
            h.update(chunk)
            n += len(chunk)
    return h.hexdigest(), n


def _same(path: Path, sha: str, size: int) -> bool:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_size == size and _sha_of(path)[0] == sha


def _place(tmp: Path, day: Path, stem: str, suffix: str, sha: str, size: int) -> tuple[Path, bool]:
    """書き切った一時のファイルを day/<stem><-n><suffix> に置く（上書きしない）。（道、新しく置いたか）。

    同じ中身が在れば、それを使う（新しく置かない）。一時のファイルは、置いても置かなくても消す。
    """
    n = 0
    try:
        while True:
            dst = day / (f"{stem}-{n}{suffix}" if n else f"{stem}{suffix}")
            if os.path.lexists(dst):
                if _same(dst, sha, size):
                    return dst, False
                n += 1
                continue
            try:
                os.link(tmp, dst)
            except FileExistsError:
                continue
            _fsync_dir(day)
            return dst, True
    finally:
        tmp.unlink(missing_ok=True)


def _state_now(ctx, person: str) -> str:
    """人の台帳をファイルから読み直した、その人の状態（open、suspended、closed、deleted、unknown、unreadable）。

    メモリの覚え（People の読み置き）を使わない。管理の命令（admin）は別の過程で台帳を書くので。
    """
    try:
        data = json.loads(ctx.settings.people_file.read_text("utf-8"))
    except (OSError, ValueError):
        return "unreadable"
    people = data.get("people") if isinstance(data, dict) else None
    e = people.get(person) if isinstance(people, dict) else None
    st = e.get("state") if isinstance(e, dict) else None
    return st if isinstance(st, str) else "unknown"


class _Writes:
    """一つの受けで人のフォルダーに置く物。置く前と置いた後に人の台帳を読み直し、閉じていれば置いた物を消して断る。

    置いた物: 新しく置いたファイル（同じ中身の在る物を使った時は入らない）と、新しく作った dir。
    在った観察を書き替えた時は戻さない（閉じた人のフォルダーは、どのみち全部消える）。
    """

    def __init__(self, ctx, person: str, folder: Path) -> None:
        self.ctx = ctx
        self.person = person
        self.folder = folder
        self.dirs: list[Path] = []
        self.files: list[Path] = []

    def guard(self) -> None:
        """人が開いていて、根が在るか（台帳をファイルから読み直す）。違えば NoFolder。"""
        from .people import NoFolder

        state = _state_now(self.ctx, self.person)
        if state != "open":
            raise NoFolder(state)
        try:
            st = os.lstat(self.folder)
        except FileNotFoundError:
            raise NoFolder("missing") from None
        if not stat.S_ISDIR(st.st_mode):
            raise NoFolder("outside")

    def subdir(self, *parts: str) -> Path:
        return _subdir(self.folder, *parts, made=self.dirs)

    def place(self, tmp: Path, day: Path, stem: str, suffix: str, sha: str, size: int) -> Path:
        dst, new = _place(tmp, day, stem, suffix, sha, size)
        if new:
            self.files.append(dst)
        return dst

    def put(self, path: Path, tmp: Path) -> None:
        """書き切った一時のファイルで path を置き換える（在れば上書き。無かった時は置いた物に数える）。"""
        new = not os.path.lexists(path)
        try:
            os.replace(tmp, path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        if new:
            self.files.append(path)
        _fsync_dir(path.parent)

    def create(self, path: Path, text: str) -> None:
        """無い時だけ作る（O_EXCL）。在れば触らない。"""
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except FileExistsError:
            return
        self.files.append(path)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())

    def placed_bytes(self) -> int:
        n = 0
        for f in self.files:
            try:
                n += os.lstat(f).st_size
            except OSError:
                pass
        return n

    def undo(self) -> None:
        for f in reversed(self.files):
            try:
                os.unlink(f)
            except OSError:
                pass
        for d in reversed(self.dirs):
            try:
                os.rmdir(d)
            except OSError:
                pass

    def run(self, fn):
        """guard → fn() → guard。閉じていた・根が消えていた・途中で落ちた時は、置いた物を消してから上げる。

        根が消えていて書けなかった時（FileNotFoundError）は NoFolder にする。
        """
        from .people import NoFolder

        try:
            self.guard()
            out = fn()
            self.guard()
            return out
        except FileNotFoundError:
            self.undo()
            state = _state_now(self.ctx, self.person)
            if state != "open":
                raise NoFolder(state) from None
            # 開いている人の「ファイルが無い」は、閉じた事と別の誤り（検-098 の 11）
            raise ReceiveError(500, "store", STORE_TEXT) from None
        except BaseException:
            self.undo()
            raise


# ---------------------------------------------------------------- 写真


def _socket(ctx) -> str | None:
    return str(ctx.settings.decoder) if ctx.settings.decoder else None


DECODE_TEXT = {
    "not_allowed": "送れるのは、スマートフォンで撮った写真（JPEG、HEIC）だけです。",
    "too_big": "写真が大きすぎます。一枚 12 MB までです。",
    "too_many_pixels": "写真の画素が多すぎます。",
    "unavailable": "今、写真を受けられません。少し待ってから、もう一度送ってください。",
    "timeout": "写真を確かめるのに時間がかかりすぎました。もう一度送ってください。",
}


def _decode(ctx, raw: bytes, kind: str) -> D.Decoded:
    try:
        return D.decode(raw, kind, socket_path=_socket(ctx))
    except D.DecodeError as e:
        if e.code in ("unavailable", "timeout", "broken"):
            raise ReceiveError(503, "decode", DECODE_TEXT.get(e.code, DECODE_TEXT["unavailable"])) from None
        raise ReceiveError(415, e.code, DECODE_TEXT.get(e.code, "写真を読めませんでした。")) from None


OBS_NAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{6}\Z")  # 観察の名（observations/<名>.md）
JOIN_LIFE = 600.0  # 分けて送った束を、先の束の観察に足せる間（秒。受け口が作ってから）


def _join_target(ctx, person: str, folder: Path, name) -> Path | None:
    """先の束の観察の名から、足してよい観察の道。違えば None（新しく作る。断らない）。人の錠の中で呼ぶ。

    名の形が観察の名、受け口がこの人に答えた物（メモリの覚え）、答えてから JOIN_LIFE 秒の内、
    その人のフォルダーに普通のファイルとして在る、の全部の時だけ。
    """
    if not isinstance(name, str) or not OBS_NAME_RE.match(name):
        return None
    made = ctx.made_observations.get(person, {}).get(name)
    if made is None or time.monotonic() - made > JOIN_LIFE:
        return None
    path = folder / "observations" / f"{name}.md"
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return path if stat.S_ISREG(st.st_mode) else None


def store_photos(
    ctx, person: str, photos: list[bytes], record: str = "", language: str = "", observation=None
) -> dict:
    """写真と本人の言葉から観察を作る。{"observation": <観察の名>, "files": [{"name", "sha256", "size"}]}。

    files は送られた順。name はフォルダーからの相対の道。sha256 は盤に書き切った後に読み直した物。
    observation は、先の束の答えの観察の名（大きすぎて分けて送った時）。足してよい物なら、その観察に足す。
    人のフォルダーが渡せなければ people.NoFolder、断る時は ReceiveError。呼ぶ側は ctx.active.enter の中で呼ぶ。
    """
    if not 1 <= len(photos) <= PHOTOS_MAX:
        raise ReceiveError(400, "photos", f"写真は 1〜{PHOTOS_MAX} 枚です。")
    if any(len(p) > PHOTO_MAX for p in photos):
        raise ReceiveError(413, "photo_too_large", DECODE_TEXT["too_big"])
    total = sum(map(len, photos))
    if total > PHOTOS_TOTAL_MAX:
        raise ReceiveError(413, "too_large", "一度に送る写真が多すぎます。分けて送ってください。")
    if len(record) > RECORD_MAX:
        raise ReceiveError(413, "too_large", "言葉が長すぎます。")
    folder = ctx.people.folder(person)
    _full(ctx.people.can_store(person, total * 2))  # 元と小さくした物（小さくした物は元より小さい）
    decoded = [_decode(ctx, raw, "photo") for raw in photos]  # 一枚でも解けなければ、何も置かない
    for d in decoded:
        if d.format not in SUFFIX:
            raise ReceiveError(415, "not_allowed", DECODE_TEXT["not_allowed"])

    tmp_dir = ctx.settings.tmp_dir
    now = dt.datetime.now().replace(microsecond=0)
    whens = [d.taken or now for d in decoded]
    order = sorted(range(len(photos)), key=lambda i: whens[i])  # 撮った順に名を取る（import_photos と同じ）
    # 先に一時の置き場に書き切る（人のフォルダーにはまだ何も置かない）
    temps: list[Path] = []
    try:
        staged = {}
        for i in order:
            orig = _tmp_file(tmp_dir, photos[i])
            temps.append(orig)
            small = _tmp_file(tmp_dir, decoded[i].jpeg) if decoded[i].jpeg else None
            if small is not None:
                temps.append(small)
            staged[i] = (orig, small)
        w = _Writes(ctx, person, folder)

        def put_all():
            files: list[dict | None] = [None] * len(photos)
            placed: list[tuple[dt.datetime, str, D.Decoded]] = []
            for i in order:
                raw, d, when = photos[i], decoded[i], whens[i]
                day = when.strftime("%Y-%m-%d")
                sha = hashlib.sha256(raw).hexdigest()
                orig, small = staged[i]
                dst = w.place(
                    orig, w.subdir("photos", day), when.strftime("%H%M%S"), SUFFIX[d.format], sha, len(raw)
                )
                rel = dst.relative_to(folder).as_posix()
                if small is not None:
                    w.subdir(SMALL, day)
                    w.put(folder / small_path(rel), small)
                got, size = _sha_of(dst)  # 盤に書き切った物を読み直す（26）
                if got != sha or size != len(raw):
                    raise ReceiveError(
                        500, "store", "書いた物が送られた物と違います。もう一度送ってください。"
                    )
                files[i] = {"name": rel, "sha256": got, "size": size}
                placed.append((when, rel, d))
            target = _join_target(ctx, person, folder, observation)
            obs = _observation(ctx, w, placed, record, language, target)
            return {"observation": Path(obs.filename).stem, "files": files}

        with ctx.locks.of(person):  # 同じ人の受けは一つずつ（検-091）
            out = w.run(put_all)
        ctx.people.add_usage(person, w.placed_bytes())
        return out
    finally:
        for t in temps:
            t.unlink(missing_ok=True)


def _observation(
    ctx, w: _Writes, placed, record: str, language: str, target: Path | None = None
) -> R.Observation:
    """観察の骨（写真、場所、本人の言葉）。同じ名の観察が在れば写真と言葉を足す。読みは呼ばない（24）。

    場所は Decoded の座標から photos.location で（Pillow を使わない）。在る観察に足す時は、在る場所を保つ
    （前の写真の座標を読み直すと写真を開く事になるので）。
    """
    folder = w.folder
    f = R.Folder(folder)
    # Folder.init と同じ形を、根を作らずに（init は parents=True で根まで作るので使わない）
    for name in ("photos", "observations", "public"):
        w.subdir(name)
    w.create(f.place, f"## {R.H_DATA}\n{R.EMPTY}\n\n## {R.H_RECORD}\n{R.EMPTY}\n")
    w.create(f.next, "".join(f"## {h}\n{R.EMPTY}\n\n" for h in R.NEXT_HEADINGS).rstrip("\n") + "\n")
    w.create(f.connections, "")
    first = min(w for w, _, _ in placed)
    rels = [r for _, r, _ in sorted(placed, key=lambda x: x[0])]
    infos = [PhotoInfo(d.lat, d.lon, d.taken) for _, _, d in sorted(placed, key=lambda x: x[0])]
    lg = lang.normalize(language) or lang.FALLBACK
    obs = R.Observation(date=first.strftime("%Y-%m-%d"), time=first.strftime("%H:%M:%S"), language=lg)
    path = target or f.observation_path(obs)
    new = not os.path.lexists(path)
    if not new:
        if path.is_symlink():
            raise ReceiveError(409, "folder", "フォルダーの形が違います。預かる人に知らせてください。")
        obs = R.Observation.read(path)
        obs.photos = list(dict.fromkeys(obs.photos + rels))
        if obs.location is None:
            obs.location = location(infos)
    else:
        obs.photos = rels
        obs.location = location(infos)
    have = {(x.key, x.text) for x in obs.record}
    for x in R.parse_lines(record or ""):
        if x.key in R.Observation.RECORD_KEYS and (x.key, x.text) not in have:
            obs.say(x.key, x.text)
            have.add((x.key, x.text))
    w.put(path, _tmp_file(ctx.settings.tmp_dir, obs.render().encode("utf-8")))
    # 受け口が答えた観察を覚える（作った時も、在る観察に足した時も。分けて送った次の束が足せる様に）
    mine = ctx.made_observations.setdefault(w.person, {})
    now = time.monotonic()
    for k in [k for k, t in mine.items() if now - t > JOIN_LIFE]:
        del mine[k]
    mine[Path(obs.filename).stem] = now
    return obs


# ---------------------------------------------------------------- 動画


class Videos:
    """途中の動画。メモリの表の鍵は人の id から（人 → upload → 中身）。塊は tmp_dir/video/<人>/<upload>/<n>。

    同じ人の始め・塊の数え・仕上げは、人の錠（ctx.locks）の中で一つずつ（検-091、100）。
    塊の量は、受ける前に錠の中で取り置き、受け終えたら戻す（並べた塊で置ける量を越えられない）。
    仕上げの答えは一日覚え、二度目の仕上げには同じ答えを返す。
    """

    def __init__(self, ctx, clock=time.time) -> None:
        self.ctx = ctx
        self.clock = clock
        self._up: dict[str, dict[str, dict]] = {}
        self._done: dict[str, dict[str, tuple[float, dict]]] = {}
        self._reserved: dict[str, int] = {}
        self._inflight: set[tuple[str, str, int]] = set()
        self._lock = threading.Lock()

    @property
    def base(self) -> Path:
        return self.ctx.settings.tmp_dir / "video"

    def _person_dir(self, person: str) -> Path:
        from .people import id_ok

        if not id_ok(person):
            raise ReceiveError(400, "form", "")
        return self.base / person

    def pending_bytes(self, person: str) -> int:
        """その人の途中の塊の大きさの合計（置ける量に数える）。"""
        total = 0
        base = self._person_dir(person)
        if not base.is_dir() or base.is_symlink():
            return 0
        for up in os.scandir(base):
            if not up.is_dir(follow_symlinks=False):
                continue
            for c in os.scandir(up.path):
                st = c.stat(follow_symlinks=False)
                if stat.S_ISREG(st.st_mode):
                    total += st.st_size
        return total

    def _taken(self, person: str) -> int:
        """置いた塊と、取り置いた分の合計。"""
        with self._lock:
            reserved = self._reserved.get(person, 0)
        return self.pending_bytes(person) + reserved

    def sweep(self) -> None:
        """一日より古い途中の動画と、開いていない人（閉じた・消した・台帳に無い）の途中の動画を消す。

        起きた時にも呼ぶ（検-096 の 3）。
        """
        now = self.clock()
        if self.base.is_dir():
            for pdir in os.scandir(self.base):
                if not pdir.is_dir(follow_symlinks=False):
                    continue
                if _state_now(self.ctx, pdir.name) not in ("open", "suspended"):
                    shutil.rmtree(pdir.path, ignore_errors=True)
                    with self._lock:
                        self._up.pop(pdir.name, None)
                    continue
                for up in os.scandir(pdir.path):
                    try:
                        old = now - up.stat(follow_symlinks=False).st_mtime > UPLOAD_LIFE
                    except OSError:
                        continue
                    if old:
                        shutil.rmtree(up.path, ignore_errors=True)
                        with self._lock:
                            self._up.get(pdir.name, {}).pop(up.name, None)
        with self._lock:
            for table in (self._up, self._done):
                for pid in list(table):
                    for u, meta in list(table[pid].items()):
                        made = meta["created"] if isinstance(meta, dict) else meta[0]
                        if now - made > UPLOAD_LIFE:
                            del table[pid][u]
                    if not table[pid]:
                        del table[pid]

    def forget(self, person: str) -> None:
        """その人の途中の動画を全部消す（人を消す時）。"""
        with self._lock:
            self._up.pop(person, None)
            self._done.pop(person, None)
            self._reserved.pop(person, None)
        base = self._person_dir(person)
        if base.is_symlink():
            base.unlink()
        elif base.exists():
            shutil.rmtree(base, ignore_errors=True)

    def _meta(self, person: str, upload: str) -> dict:
        with self._lock:
            meta = self._up.get(person, {}).get(upload) if UPLOAD_RE.match(upload or "") else None
        if meta is None:
            raise ReceiveError(404, "upload", "この動画の送りは見つかりません。初めから送り直してください。")
        return meta

    def start(self, person: str, size, sha256, where: dict | None = None) -> str:
        """新しい動画の送りを始め、upload の名（サーバーが作る）を返す。where は where_of の物（撮った時と所）。"""
        if not isinstance(size, int) or isinstance(size, bool) or not 1 <= size <= VIDEO_MAX:
            raise ReceiveError(400, "size", "動画は 2 GB までです。")
        if not isinstance(sha256, str) or not SHA_RE.match(sha256):
            raise ReceiveError(400, "sha256", "")
        self.ctx.people.folder(person)
        self.sweep()
        with self.ctx.locks.of(person):
            with self._lock:
                if len(self._up.get(person, {})) >= UPLOADS_MAX:
                    raise ReceiveError(
                        429, "uploads", "送っている途中の動画が多すぎます。先の物を送り終えてください。"
                    )
            _full(self.ctx.people.can_store(person, self._taken(person) + size))
            upload = secrets.token_hex(16)
            self.base.mkdir(mode=0o700, exist_ok=True)
            pdir = self._person_dir(person)
            pdir.mkdir(mode=0o700, exist_ok=True)
            if pdir.is_symlink():
                raise ReceiveError(409, "folder", "")
            (pdir / upload).mkdir(mode=0o700)
            with self._lock:
                self._up.setdefault(person, {})[upload] = {
                    "size": size,
                    "sha256": sha256,
                    "created": self.clock(),
                    "where": dict(where or {}),
                }
        return upload

    def chunk_target(self, person: str, upload: str, n: int, declared: int | None) -> tuple[Path, int]:
        """塊を受ける前の確かめと取り置き（錠の中）。（書く一時の道、受けてよい上限のバイト）。

        同じ番号の塊を受けている途中なら 409。受け終えたら、必ず release で取り置きを戻す。
        """
        meta = self._meta(person, upload)
        if not isinstance(n, int) or not 0 <= n < CHUNKS_MAX:
            raise ReceiveError(400, "chunk", "")
        self.ctx.people.folder(person)
        limit = min(CHUNK_MAX, meta["size"])
        if declared is not None and declared > limit:
            raise ReceiveError(413, "too_large", "塊が大きすぎます。100 MB より小さく分けてください。")
        amount = declared if declared is not None else limit
        with self.ctx.locks.of(person):
            key = (person, upload, n)
            with self._lock:
                if key in self._inflight:
                    raise ReceiveError(409, "chunk_busy", "同じ塊を受けている途中です。")
            _full(self.ctx.people.can_store(person, self._taken(person) + amount))
            with self._lock:
                self._inflight.add(key)
                self._reserved[person] = self._reserved.get(person, 0) + amount
                meta.setdefault("amounts", {})[n] = amount
        d = self._person_dir(person) / upload
        return d / f"{n}.{secrets.token_hex(6)}.tmp", amount

    def release(self, person: str, upload: str, n: int) -> None:
        """塊の取り置きを戻す（受け終えた時も、やめた時も。二度呼んでもよい）。"""
        with self._lock:
            key = (person, upload, n)
            if key not in self._inflight:
                return
            self._inflight.discard(key)
            amount = self._up.get(person, {}).get(upload, {}).get("amounts", {}).pop(n, 0)
            left = self._reserved.get(person, 0) - amount
            if left > 0:
                self._reserved[person] = left
            else:
                self._reserved.pop(person, None)

    def chunk_done(self, person: str, upload: str, n: int, tmp: Path) -> int:
        """書き切った塊を n の名に置く（同じ番号は置き換え）。塊の合計が size を超えれば断る。今の合計を返す。"""
        meta = self._meta(person, upload)
        self.ctx.people.folder(person)
        with self.ctx.locks.of(person):
            d = tmp.parent
            os.replace(tmp, d / str(n))
            _fsync_dir(d)
            os.utime(d)
            have = sum(os.lstat(d / c).st_size for c in os.listdir(d) if c.isdigit())
            if have > meta["size"]:
                (d / str(n)).unlink(missing_ok=True)
                raise ReceiveError(413, "too_large", "塊の合計が、始めに言った大きさを超えました。")
        return have

    def _drop(self, person: str, upload: str) -> None:
        shutil.rmtree(self._person_dir(person) / upload, ignore_errors=True)
        with self._lock:
            self._up.get(person, {}).pop(upload, None)

    def done(self, person: str, upload: str) -> dict:
        """塊を繋いで全体の sha256 を見て、頭だけ解いて形を見て、動画として置く。{"observation", "sha256", "size"}。

        observation は置いた動画の道（videos/<日>/<時刻>.mp4。動画は観察を作らない。家のサーバーと同じ）。
        人の錠の中で一つずつ。二度目の仕上げは、置いた物に触らず、同じ答えを返す（検-091 の 1）。
        繋ぐ時は、塊を一つずつ全体のファイル（毎回新しい名、O_EXCL）に写しては消すので、盤を二倍使わない。
        """
        with self.ctx.locks.of(person):
            with self._lock:
                got = self._done.get(person, {}).get(upload)
            if got is not None:
                return dict(got[1])
            meta = self._meta(person, upload)
            folder = self.ctx.people.folder(person)
            d = self._person_dir(person) / upload
            names = sorted((c for c in os.listdir(d) if c.isdigit()), key=int)
            if [int(c) for c in names] != list(range(len(names))) or not names:
                raise ReceiveError(400, "chunks", "塊が揃っていません。足りない塊を送ってください。")
            if sum(os.lstat(d / c).st_size for c in names) != meta["size"]:
                raise ReceiveError(400, "chunks", "塊が揃っていません。足りない塊を送ってください。")
            biggest = max(os.lstat(d / c).st_size for c in names)
            _full(self.ctx.people.can_store(person, biggest))  # 写す間だけ、塊一つ分が増える
            with open(d / names[0], "rb") as f0:  # 形は、繋ぐ前に頭だけで見る（解けない時に塊を残す）
                first = f0.read(D.VIDEO_HEAD_MAX)
            try:
                _decode(self.ctx, first, "video")
            except ReceiveError as e:
                if e.status == 415:
                    self._drop(person, upload)
                    raise ReceiveError(
                        415, "mp4_only", "送れるのは、スマートフォンで撮った動画（MP4）だけです。"
                    ) from None
                raise
            whole = d / f"whole.{secrets.token_hex(8)}"
            h = hashlib.sha256()
            size = 0
            copying = True
            try:
                fd = os.open(
                    whole, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600
                )
                with os.fdopen(fd, "wb") as out:
                    for c in names:
                        with open(d / c, "rb") as src:
                            while buf := src.read(COPY):
                                h.update(buf)
                                size += len(buf)
                                out.write(buf)
                        out.flush()
                        os.fsync(out.fileno())
                        os.unlink(d / c)
                copying = False
                sha = _sha_of(whole)[0]  # 書いた物を読み直して比べる
                if size != meta["size"] or sha != meta["sha256"] or h.hexdigest() != sha:
                    self._drop(person, upload)
                    raise ReceiveError(
                        422, "sha256", "届いた動画が、始めに言った物と違います。初めから送り直してください。"
                    )
                where = meta.get("where") or {}
                when = (
                    dt.datetime.fromisoformat(where["taken"])
                    if where.get("taken")
                    else dt.datetime.now().replace(microsecond=0)
                )
                day = when.strftime("%Y-%m-%d")
                w = _Writes(self.ctx, person, folder)

                def put():
                    dst = w.place(whole, w.subdir("videos", day), when.strftime("%H%M%S"), ".mp4", sha, size)
                    side = {"taken": when.isoformat(timespec="seconds")}
                    side.update({k: where[k] for k in ("lat", "lon") if k in where})
                    w.create(dst.with_suffix(".json"), json.dumps(side, ensure_ascii=False, indent=1))
                    return dst

                dst = w.run(put)
            except BaseException:
                if copying:  # 塊を写しかけて落ちた。この送りは、もう繋げない
                    self._drop(person, upload)
                raise
            finally:
                whole.unlink(missing_ok=True)
            got_sha, n = _sha_of(dst)
            self.ctx.people.add_usage(person, w.placed_bytes())
            out = {"observation": dst.relative_to(folder).as_posix(), "sha256": got_sha, "size": n}
            self._drop(person, upload)
            with self._lock:
                self._done.setdefault(person, {})[upload] = (self.clock(), out)
            return dict(out)
