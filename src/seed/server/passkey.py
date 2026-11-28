# SPDX-License-Identifier: AGPL-3.0-or-later
"""パスキー（WebAuthn）の置き場、問いの値、受け取りコード（設計書 §5.22）。

作者 2026-11-19「結局は、認証をつけるしかない」「これからのアプリは認証をきちんとつけないといけなくなる」。

- ここは seed のほかの部品を import しない（digitaldoor に写せるように）。使うのは標準の部品と `webauthn` だけ。
  `webauthn` は使う時に読む。入っていなくてもサーバーは起きる（`available()` が False）。
- パスキーのファイルは JSON。持つのは公開の鍵だけで、秘密の鍵は本人の端末から出ない。
  取り消した行は消さず、日を書く（台帳と同じ）。
- 問いの値（challenge）と受け取りコードはメモリだけ。5 分で消え、一度きり。覚える数に上限を置き、古い物から捨てる。
- 人の見分け（設計書 §5.27 の 9）: 呼ぶ側が人の id（person）を渡せば、行に持ち、呼び名でなく person で引く。
  WebAuthn の利用者の番号（user handle）も person から作る。渡さなければ今の通り呼び名で見分ける（公開の seed）。
"""

from __future__ import annotations

import contextlib
import datetime as dt
import ipaddress
import json
import logging
import os
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]

ENV_PASSKEYS = "SEED_PASSKEYS"
FILE_NAME = "passkeys.json"  # SEED_PASSKEYS が無ければ台帳の隣
LIFE = 300  # 問いの値と受け取りコードの命（秒）
KEEP = 1000  # 覚える数の上限
OWNER_KEEP = 20  # 一つの番地が同時に持てる問いの値の数
TIMEOUT_MS = LIFE * 1000  # 端末に渡す待ち時間
CODE_DIGITS = 8  # 受け取りコードの桁（一億通り）
SECRET_FIELDS = ("private_key", "challenge", "token", "code")  # 置かない欄

_held = threading.Lock()  # 置き場の鍵が使えない時の代わり（一つの process の中だけ）
_warned: set[str] = set()  # 鍵をかけられないと書いた置き場（一つの process で一度）
log = logging.getLogger(__name__)


class PasskeyError(Exception):
    """パスキーのファイルを読めない、形が違う、足せない。"""


class Rejected(Exception):
    """端末の答えを断った。reason は短い語（記録と応答に出す）。鍵や問いの値は入れない。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def available() -> bool:
    """webauthn の部品が入っているか。"""
    try:
        import webauthn  # noqa: F401
    except ImportError:
        return False
    return True


def b64u(data: bytes) -> str:
    """bytes を base64url（詰め物無し）に。"""
    from webauthn.helpers import bytes_to_base64url

    return bytes_to_base64url(data)


def unb64u(text: str) -> bytes:
    from webauthn.helpers import base64url_to_bytes

    return base64url_to_bytes(text)


def passkeys_path(
    path: str | Path | None = None, tokens: Path | None = None, env: dict | None = None
) -> Path | None:
    """パスキーのファイル。path、無ければ SEED_PASSKEYS、無ければ台帳の隣の passkeys.json。どれも無ければ None。"""
    env = os.environ if env is None else env
    p = path or env.get(ENV_PASSKEYS, "").strip()
    if p:
        return Path(p).expanduser()
    return Path(tokens).parent / FILE_NAME if tokens is not None else None


def site(public_url: str) -> tuple[str, str] | None:
    """SEED_PUBLIC_URL から（名、元）。名は host、元は scheme://host[:port]。ブラウザーが断る形は None。

    W3C WebAuthn Level 3 は、名に IP アドレスを通さず、http は localhost だけを通す。
    なので https か http://localhost だけ、host が IP アドレス（IPv4 も IPv6 も）なら None にする。
    """
    try:
        u = urlsplit((public_url or "").strip())
        host, port = u.hostname, u.port
    except ValueError:
        return None
    if not host or u.scheme not in ("https", "http"):
        return None
    if u.scheme == "http" and host != "localhost":
        return None
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return None
    origin = f"{u.scheme}://{host}" + (f":{port}" if port else "")
    return host, origin


# ---- パスキーのファイル


def _parse(text: str) -> list[dict]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise PasskeyError("パスキーのファイルが JSON として読めない") from None
    keys = data.get("passkeys") if isinstance(data, dict) else None
    if not isinstance(keys, list) or not all(isinstance(k, dict) for k in keys):
        raise PasskeyError('パスキーのファイルは {"passkeys": [...]} の形で書く')
    for k in keys:
        if not all(isinstance(k.get(f), str) for f in ("name", "id", "public_key")):
            raise PasskeyError("パスキーの一件に name か id か public_key が無い")
        if not isinstance(k.get("scope"), list):
            raise PasskeyError(f"パスキーの {k['name']} の scope は並びで書く")
        if any(f in k for f in SECRET_FIELDS):
            raise PasskeyError(f"パスキーの {k['name']} に置かない欄がある")
        if "person" in k and not (isinstance(k["person"], str) and k["person"]):
            raise PasskeyError(f"パスキーの {k['name']} の person は空でない文字で書く")
    return keys


def load(path: Path) -> list[dict]:
    """全部。無ければ空。"""
    try:
        text = Path(path).read_text("utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as e:
        raise PasskeyError(f"パスキーのファイルを読めない: {path} ({type(e).__name__})") from None
    return _parse(text)


@contextlib.contextmanager
def _locked(path: Path):
    """読んで書き直す間の鍵。サーバーの中の別の手とも、別の process（seed passkey revoke）とも重ならない。

    台帳の鍵（gate._locked）と同じ形の写し（ほかの部品を import しないため）。置き場のフォルダーに
    fcntl.flock をかけ、新しいファイルは作らない。flock が無いか、フォルダーを開けない時は process の中だけの鍵。
    中で、もう一度この鍵を取らない（台帳の鍵とも、同じフォルダーなら重ねて取らない）。
    """
    parent = Path(path).parent
    parent.mkdir(parents=True, exist_ok=True)
    fd = -1
    if fcntl is not None:
        try:
            fd = os.open(parent, os.O_RDONLY)
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError as e:
            if fd >= 0:
                os.close(fd)
            fd = -1
            if str(parent) not in _warned:
                _warned.add(str(parent))
                log.warning(
                    "パスキーの置き場に鍵をかけられない（%s, %s）。process をまたぐ鍵は効いていない",
                    parent,
                    type(e).__name__,
                )
    if fd < 0:
        with _held:
            yield
        return
    try:
        yield
    finally:
        os.close(fd)  # 閉じれば flock も外れる


def save(path: Path, keys: list[dict]) -> None:
    """書く。新しく作る時は 600。在る物の許可と持ち主は変えない（台帳と同じ書き方）。

    一時のファイルの名は書くたびに違う。書けなければ消す。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    old = path.stat() if path.exists() else None
    mode = old.st_mode & 0o777 if old else 0o600
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"passkeys": keys}, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.chmod(tmp, mode)
        if old is not None:
            try:
                os.chown(tmp, old.st_uid, old.st_gid)
            except OSError:
                pass
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def live(entry: dict) -> bool:
    return not entry.get("revoked")


def find(keys: list[dict], cred_id: str) -> dict | None:
    """鍵の番号の一件（取り消した物も）。無ければ None。"""
    for k in keys:
        if k["id"] == cred_id:
            return k
    return None


def _mine(k: dict, name: str, person: str | None) -> bool:
    """その人の行か。person を渡せば person だけで見る（呼び名は見ない）。無ければ呼び名で見る。"""
    return k.get("person") == person if person is not None else k["name"] == name


def live_ids(keys: list[dict], name: str, person: str | None = None) -> list[str]:
    """その人の生きている鍵の番号（登録の時に、同じ端末で二つ作らないように渡す）。

    person を渡せば person で引く（同じ呼び名のほかの人の鍵は入らない）。無ければ呼び名で引く。
    """
    return [k["id"] for k in keys if _mine(k, name, person) and live(k)]


def person_handle(person: str) -> str:
    """人の id から作る利用者の番号（base64url）。同じ id からはいつも同じ物。

    人の id はサーバーが作る乱数で、呼び名も個人の事も入らない（WebAuthn は利用者の番号に個人の事を入れない様に言う）。
    WebAuthn の上限は 64 バイト。
    """
    raw = person.encode("utf-8")
    if not raw or len(raw) > 64:
        raise PasskeyError("人の id の長さが違う")
    return b64u(raw)


def user_handle(keys: list[dict], name: str, person: str | None = None) -> str:
    """その人の利用者の番号（base64url）。

    person を渡せば person から作る（呼び名から作らない。同じ呼び名の二人が同じ番号にならない）。
    無ければ呼び名で探し、在れば同じ物、無ければ新しく（乱数 16 バイト）。
    """
    if person is not None:
        return person_handle(person)
    for k in keys:
        if k["name"] == name and isinstance(k.get("user"), str):
            return k["user"]
    return b64u(secrets.token_bytes(16))


def add(
    path: Path,
    name: str,
    scopes: list[str],
    cred_id: str,
    public_key: str,
    sign_count: int,
    user: str,
    transports: list[str] | None = None,
    today: dt.date | None = None,
    person: str | None = None,
) -> dict:
    """一件足す。同じ鍵の番号が在れば断る。person を渡せば行に持つ（その時 user は person から作った物に限る）。"""
    today = today or dt.date.today()
    if person is not None and user != person_handle(person):
        raise PasskeyError("利用者の番号が人の id と合わない")
    with _locked(path):
        keys = load(path)
        if find(keys, cred_id) is not None:
            raise PasskeyError("このパスキーはもう在る")
        entry = {
            **({"person": person} if person is not None else {}),
            "name": name,
            "scope": list(dict.fromkeys(scopes)),
            "id": cred_id,
            "public_key": public_key,
            "sign_count": int(sign_count),
            "user": user,
            "created": today.isoformat(),
            "last_used": "",
        }
        if transports:
            entry["transports"] = [str(t) for t in transports]
        keys.append(entry)
        save(path, keys)
    return entry


def touch(path: Path, cred_id: str, sign_count: int, today: dt.date | None = None) -> None:
    """入った時に、使った回数と最後に使った日を書く。"""
    today = today or dt.date.today()
    with _locked(path):
        keys = load(path)
        k = find(keys, cred_id)
        if k is None:
            raise PasskeyError("そのパスキーが無い")
        k["sign_count"] = int(sign_count)
        k["last_used"] = today.isoformat()
        save(path, keys)


def revoke(path: Path, name: str = "", today: dt.date | None = None, person: str | None = None) -> int:
    """その人の生きているパスキーを取り消す。行は消さず、日を書く。取り消した数（0 もある）。

    person を渡せば person で引く（呼び名は見ない）。無ければ呼び名で引く。
    書いた後に読み直し、取り消した物が取り消したままかを見る。違えば PasskeyError。
    """
    today = today or dt.date.today()
    with _locked(path):
        keys = load(path)
        done = []
        for k in keys:
            if _mine(k, name.strip(), person) and live(k):
                k["revoked"] = today.isoformat()
                done.append(k["id"])
        if done:
            save(path, keys)
    if done:
        now = load(path)
        if any((k := find(now, i)) is None or live(k) for i in done):
            raise PasskeyError(f"{name or 'その人'} の取り消しがファイルに残っていない。もう一度取り消す")
    return len(done)


def remove(path: Path, cred_id: str, person: str, today: dt.date | None = None) -> bool:
    """その人（person）の生きている鍵を一つ取り消す（行は消さず、日を書く）。外したら True。

    鍵の番号の行が無い、もう取り消した、person の行でない時は、何もせず False。本人が一つを外す時に使う
    （最後の一つかを見るのは呼ぶ側）。
    """
    if not isinstance(person, str) or not person:
        raise PasskeyError("person が要る")
    today = today or dt.date.today()
    with _locked(path):
        keys = load(path)
        k = find(keys, cred_id)
        if k is None or k.get("person") != person or not live(k):
            return False
        k["revoked"] = today.isoformat()
        save(path, keys)
    return True


def forget(path: Path, person: str) -> int:
    """その人（person）の行を、取り消しの印でなく行ごとファイルから外す（人を消す時。設計書 §5.27 の 29）。外した数。

    呼び名、公開の鍵、利用者の番号も残らない。person の無い行（公開の seed の形）は触らない。
    書いた後に読み直し、その人の行が残っていれば PasskeyError。
    """
    if not isinstance(person, str) or not person:
        raise PasskeyError("person が要る")
    with _locked(path):
        keys = load(path)
        kept = [k for k in keys if k.get("person") != person]
        n = len(keys) - len(kept)
        if n:
            save(path, kept)
    if n and any(k.get("person") == person for k in load(path)):
        raise PasskeyError("その人のパスキーがファイルに残っている。もう一度外す")
    return n


def rows(path: Path, person: str | None = None) -> list[dict]:
    """一覧に出す物。公開の鍵と利用者の番号は出さない。鍵の番号は頭の 8 字だけ。

    person を渡せば、その人の行だけ（本人の頁）。無ければ全部。
    """
    return [
        {
            "name": k["name"],
            "scope": list(k["scope"]),
            "id": k["id"][:8],
            "created": str(k.get("created", "")),
            "last_used": str(k.get("last_used", "")),
            "state": "live" if live(k) else "revoked",
            "revoked": str(k.get("revoked", "")),
        }
        for k in load(path)
        if person is None or k.get("person") == person
    ]


class PasskeyBook:
    """パスキーのファイルを読む側。ファイルが変われば次に聞かれた時に読み直す（取り消しは次の要求から効く）。

    読めない時は前の物を保つ。無くなれば空。
    """

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._keys: list[dict] = []
        self._stamp: tuple[int, int, int] | None = None
        self._lock = threading.Lock()
        self.error = ""  # 読めなかった時の理由（ログに出す側が見る）

    def entries(self) -> list[dict]:
        if self.path is None:
            return []
        try:
            st = self.path.stat()
            stamp: tuple[int, int, int] | None = (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            stamp = None
        with self._lock:
            if stamp is None:
                self._keys, self._stamp = [], None
            elif stamp != self._stamp:
                try:
                    self._keys, self.error = load(self.path), ""
                except PasskeyError as e:
                    self.error = str(e)
                self._stamp = stamp
            return self._keys

    def find(self, cred_id: str) -> tuple[dict | None, str]:
        """（生きている一件、""）か（None、理由）。理由は unknown | revoked。"""
        k = find(self.entries(), cred_id)
        if k is None:
            return None, "unknown"
        return (k, "") if live(k) else (None, "revoked")


# ---- メモリの置き場（問いの値と受け取りコード）


class _Store:
    """命 life 秒、一度きり、数の上限 keep（古い物から捨てる）。clock は差し替えられる（テスト）。"""

    def __init__(
        self, life: float = LIFE, keep: int = KEEP, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.life = float(life)
        self.keep = max(1, keep)
        self.clock = clock
        self._items: OrderedDict[str, tuple[float, object]] = OrderedDict()  # 古い物が前
        self._lock = threading.Lock()

    def _sweep(self, now: float) -> None:
        while self._items:
            key, (until, _) = next(iter(self._items.items()))
            if until > now:
                break
            del self._items[key]

    def _room(self, owner: str) -> None:
        """持ち主の生きている物を OWNER_KEEP - 1 まで減らす（古い物から）。値の四つ目が持ち主。空の持ち主は数えない。"""
        if not owner:
            return
        mine = [k for k, (_, v) in self._items.items() if v[3] == owner]  # 古い物が前
        for k in mine[: max(0, len(mine) - OWNER_KEEP + 1)]:
            del self._items[k]

    def _put(self, key: str, value: object) -> None:
        now = self.clock()
        self._sweep(now)
        self._items[key] = (now + self.life, value)
        while len(self._items) > self.keep:
            self._items.popitem(last=False)

    def pop(self, key: str) -> object | None:
        """取り出して消す。無い物、命の切れた物は None。"""
        with self._lock:
            now = self.clock()
            self._sweep(now)
            got = self._items.pop(key, None)
            if got is None or got[0] <= now:
                return None
            return got[1]

    def __len__(self) -> int:
        with self._lock:
            self._sweep(self.clock())
            return len(self._items)


class Pending(_Store):
    """問いの値: 乱数の番号（state）→（問いの値、register | login、添え物、持ち主）。

    持ち主（番地）を渡せば、一つの持ち主が生きている物を OWNER_KEEP まで持てる。
    超える時はその持ち主の古い物から捨てるので、一つの番地がほかの人の物を押し出せない。
    持ち主は呼ぶ側が揃えて渡す（IPv6 は /64 で一つ。番地を替えて上限を逃れられないように）。
    """

    def put(self, challenge: bytes, kind: str, extra: dict | None = None, owner: str = "") -> str:
        state = secrets.token_urlsafe(24)
        with self._lock:
            self._sweep(self.clock())
            self._room(owner)
            self._put(state, (challenge, kind, dict(extra or {}), owner))
        return state

    def take(self, state: str, kind: str) -> tuple[bytes, dict] | None:
        """一度きり。種類が違えば None（取り出したので、もう使えない）。"""
        got = self.pop(str(state or ""))
        if got is None:
            return None
        challenge, k, extra, _owner = got  # type: ignore[misc]
        return (challenge, extra) if k == kind else None


class Pickups(_Store):
    """受け取りコード: 数字 8 桁 →（呼び名、範囲、鍵の番号、持ち主）。生きている物の中で重ならない。

    持ち主の上限は Pending と同じ（OWNER_KEEP）。一人が入るを繰り返しても、ほかの人の物を押し出せない。
    """

    def issue(self, name: str, scopes: list[str], cred_id: str = "", owner: str = "") -> str:
        with self._lock:
            self._sweep(self.clock())
            self._room(owner)
            while True:
                code = f"{secrets.randbelow(10**CODE_DIGITS):0{CODE_DIGITS}d}"
                if code not in self._items:
                    break
            self._put(code, (name, list(scopes), cred_id, owner))
        return code

    def take(self, code: str) -> tuple[str, list[str], str] | None:
        """一度きり。空白とハイフンは除いて見る。（呼び名、範囲、鍵の番号）。"""
        code = "".join(c for c in str(code or "") if c not in " -　")
        if len(code) != CODE_DIGITS or not code.isdigit():
            return None
        got = self.pop(code)
        if got is None:
            return None
        name, scopes, cred_id, _owner = got  # type: ignore[misc]
        return name, scopes, cred_id


# ---- webauthn の呼び出し


def registration_options(
    rp_id: str, rp_name: str, name: str, user: str, exclude: list[str]
) -> tuple[dict, bytes]:
    """登録の問い（端末に渡す JSON の形）と、問いの値。鍵は端末に残す（resident）、本人の確かめは必須、証明は求めない。"""
    from webauthn import generate_registration_options, options_to_json
    from webauthn.helpers.structs import (
        AttestationConveyancePreference,
        AuthenticatorSelectionCriteria,
        PublicKeyCredentialDescriptor,
        ResidentKeyRequirement,
        UserVerificationRequirement,
    )

    opts = generate_registration_options(
        rp_id=rp_id,
        rp_name=rp_name,
        user_name=name,
        user_id=unb64u(user),
        user_display_name=name,
        timeout=TIMEOUT_MS,
        attestation=AttestationConveyancePreference.NONE,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=unb64u(c)) for c in exclude],
    )
    return json.loads(options_to_json(opts)), opts.challenge


def verify_registration(credential: dict, challenge: bytes, rp_id: str, origin: str) -> dict:
    """端末の答えを確かめる。通れば {id, public_key, sign_count, transports}。だめなら Rejected。"""
    from webauthn import verify_registration_response

    if not isinstance(credential, dict):
        raise Rejected("form")
    try:
        v = verify_registration_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=rp_id,
            expected_origin=origin,
            require_user_verification=True,
        )
    except Exception:  # noqa: BLE001  部品の例外の文は応答に出さない（理由の語だけ）
        raise Rejected("verify") from None
    resp = credential.get("response")
    raw = resp.get("transports") if isinstance(resp, dict) else None
    transports = [t for t in raw if isinstance(t, str)][:8] if isinstance(raw, list) else []
    return {
        "id": b64u(v.credential_id),
        "public_key": b64u(v.credential_public_key),
        "sign_count": int(v.sign_count),
        "transports": transports,
    }


def login_options(rp_id: str) -> tuple[dict, bytes]:
    """入る時の問い。鍵の一覧は渡さない（端末が持つ鍵から選ぶ形）。本人の確かめは必須。"""
    from webauthn import generate_authentication_options, options_to_json
    from webauthn.helpers.structs import UserVerificationRequirement

    opts = generate_authentication_options(
        rp_id=rp_id,
        timeout=TIMEOUT_MS,
        allow_credentials=[],
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    return json.loads(options_to_json(opts)), opts.challenge


def credential_id(credential) -> str | None:
    """答えの鍵の番号（base64url に揃えた物）。読めなければ None。"""
    if not isinstance(credential, dict) or not isinstance(credential.get("id"), str):
        return None
    try:
        return b64u(unb64u(credential["id"]))
    except Exception:  # noqa: BLE001
        return None


def verify_login(credential: dict, challenge: bytes, rp_id: str, origin: str, entry: dict) -> int:
    """入る時の答えを確かめ、新しい使った回数を返す。だめなら Rejected。

    使った回数が前より増えない答えは断る（鍵の写しの印）。ただし前も今も 0 なら通す（同期するパスキーはいつも 0）。
    利用者の番号（userHandle）が来ていれば、登録した物と同じでなければ断る。
    """
    from webauthn import verify_authentication_response

    resp = credential.get("response") if isinstance(credential, dict) else None
    if not isinstance(resp, dict):
        raise Rejected("form")
    handle = resp.get("userHandle")
    if handle:
        try:
            same = isinstance(handle, str) and b64u(unb64u(handle)) == entry.get("user")
        except Exception:  # noqa: BLE001
            same = False
        if not same:
            raise Rejected("user")
    try:
        v = verify_authentication_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=rp_id,
            expected_origin=origin,
            credential_public_key=unb64u(entry["public_key"]),
            credential_current_sign_count=int(entry.get("sign_count") or 0),
            require_user_verification=True,
        )
    except Exception:  # noqa: BLE001
        raise Rejected("verify") from None
    return int(v.new_sign_count)
