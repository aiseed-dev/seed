# SPDX-License-Identifier: AGPL-3.0-or-later
"""預かりの人の台帳と、一人に一つのフォルダー、消す順、置ける量（設計書 §5.27 の 9、20、21、23、29）。"""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from seed import records as R
from seed.hold import people as P
from seed.hold import settings as S
from seed.hold.people import NoFolder, People
from seed.hold.settings import HoldSettings, HoldSettingsError
from seed.hold.tokens import HoldTokens, TokenError
from seed.server import passkey as PK


def hold(tmp_path: Path, **kw) -> HoldSettings:
    root = tmp_path / "hold"
    root.mkdir(parents=True, exist_ok=True)
    return HoldSettings(root=root, **kw)


@pytest.fixture
def s(tmp_path) -> HoldSettings:
    return hold(tmp_path)


@pytest.fixture
def people(s) -> People:
    return People(s, disk_free=lambda: 100 * 1024**3)


@pytest.fixture
def tokens(s, people) -> HoldTokens:
    return HoldTokens(s, people)


def mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


def add_key(s: HoldSettings, pid: str, cred: str, name: str = "あい") -> None:
    PK.add(s.passkeys_file, name, ["read", "write"], cred, "pk", 0, PK.person_handle(pid), person=pid)


# ---- 設定


def test_settings_from_env_and_fixed_paths(tmp_path):
    env = {
        "SEED_HOLD_ROOT": str(tmp_path),
        "SEED_HOLD_URL": "https://hold.example.org",
        "SEED_HOLD_QUOTA_BYTES": "1000",
        "SEED_HOLD_DISK_FLOOR_BYTES": "10",
        "SEED_HOLD_DECODER": "/run/seed-decode.sock",
        "SEED_AUDIT": str(tmp_path / "audit.jsonl"),
    }
    s = HoldSettings.from_env(env)
    assert (s.root, s.public_url, s.quota_bytes, s.disk_floor_bytes) == (
        tmp_path,
        "https://hold.example.org",
        1000,
        10,
    )
    assert s.decoder == Path("/run/seed-decode.sock") and s.audit == tmp_path / "audit.jsonl"
    assert s.people_file == tmp_path / "people.json"
    assert s.tokens_file == tmp_path / "tokens.json"
    assert s.passkeys_file == tmp_path / "passkeys.json"
    assert s.people_dir == tmp_path / "people" and s.tmp_dir == tmp_path / "tmp"
    d = HoldSettings.from_env({"SEED_HOLD_ROOT": str(tmp_path)})
    assert d.quota_bytes == S.QUOTA_BYTES == 5 * 1024**3
    assert (
        d.disk_floor_bytes == S.DISK_FLOOR_BYTES == 2 * 1024**3
        and d.decoder is None
        and d.audit is None
        and d.public_url == ""
    )


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"SEED_HOLD_ROOT": "relative/place"},
        {"SEED_HOLD_ROOT": "/srv/x", "SEED_HOLD_QUOTA_BYTES": "5GB"},
        {"SEED_HOLD_ROOT": "/srv/x", "SEED_HOLD_DISK_FLOOR_BYTES": "0"},
    ],
)
def test_settings_refuse_bad_values(env):
    with pytest.raises(HoldSettingsError):
        HoldSettings.from_env(env)


def test_make_dirs_are_700_and_refuse_links(tmp_path, s):
    s.make_dirs()
    assert mode(s.people_dir) == 0o700 and mode(s.tmp_dir) == 0o700
    other = hold(tmp_path / "b")
    (tmp_path / "elsewhere").mkdir()
    (other.root / "tmp").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(HoldSettingsError):
        other.make_dirs()
    with pytest.raises(HoldSettingsError):
        HoldSettings(root=tmp_path / "nothing").make_dirs()


# ---- 人の id


def test_new_id_shape():
    for _ in range(200):
        pid = P.new_id()
        assert len(pid) == 16 and P.PERSON_RE.match(pid) and R.ID_RE.match(pid)


def test_new_id_skips_taken(monkeypatch):
    seq = iter("a" * 16 + "b" * 16)
    monkeypatch.setattr(P.secrets, "choice", lambda chars: next(seq))
    assert P.new_id({"a" * 16}) == "b" * 16


def test_same_nick_two_people(s, people):
    a = people.create("たろう")
    b = people.create("たろう")
    assert a != b
    fa, fb = people.folder(a), people.folder(b)
    assert fa != fb and fa == s.people_dir / a and fb == s.people_dir / b
    assert mode(fa) == 0o700 and mode(fb) == 0o700 and mode(s.people_dir) == 0o700
    assert mode(s.people_file) == 0o600
    assert people.nick(a) == people.nick(b) == "たろう"
    assert people.is_open(a) and people.get(a)["state"] == "open"


@pytest.mark.parametrize("nick", ["", "   ", "x" * 65, "a\nb", "a\x00b", None, 3])
def test_create_refuses_bad_nick(people, nick):
    with pytest.raises(ValueError):
        people.create(nick)


def test_deleted_id_is_not_reused(s, people, tokens, monkeypatch):
    a = people.create("けす")
    people.delete_person(a, tokens, s.passkeys_file)
    seq = iter(a + "c" * 16)
    monkeypatch.setattr(P.secrets, "choice", lambda chars: next(seq))
    b = people.create("つぎ")
    assert b == "c" * 16 and b != a
    assert people.get(a) == {"state": "deleted", "deleted": people.get(a)["deleted"]}


# ---- 人 → フォルダー


@pytest.mark.parametrize(
    "pid",
    [
        "../" + "a" * 13,
        "A" * 16,
        "a" * 15,
        "a" * 17,
        "abcdefgh-ijklmno",
        "a" * 15 + "/",
        "",
        None,
        5,
        "ａ" * 16,
    ],
)
def test_folder_refuses_bad_shapes(people, pid):
    with pytest.raises(NoFolder) as e:
        people.folder(pid)
    assert e.value.reason == "form"


def test_folder_refuses_unknown(people):
    people.create("いる")
    with pytest.raises(NoFolder) as e:
        people.folder("z" * 16)
    assert e.value.reason == "unknown"


def test_folder_refuses_closed_and_deleted(s, people, tokens, monkeypatch):
    a = people.create("とじる")
    b = people.create("けす")
    monkeypatch.setattr(P.shutil, "rmtree", _boom)
    with pytest.raises(RuntimeError):
        people.delete_person(a, tokens, s.passkeys_file)
    monkeypatch.undo()
    people.delete_person(b, tokens, s.passkeys_file)
    for pid, why in ((a, "closed"), (b, "deleted")):
        with pytest.raises(NoFolder) as e:
            people.folder(pid)
        assert e.value.reason == why
        assert not people.is_open(pid) and people.nick(pid) is None


def test_folder_refuses_missing_root_and_does_not_make_it(s, people):
    a = people.create("ない")
    (s.people_dir / a).rmdir()
    with pytest.raises(NoFolder) as e:
        people.folder(a)
    assert e.value.reason == "missing"
    assert not (s.people_dir / a).exists()
    with pytest.raises(NoFolder):
        people.can_store(a, 1)


def test_folder_refuses_a_link_out(tmp_path, s, people):
    a = people.create("そと")
    outside = tmp_path / "outside"
    outside.mkdir()
    (s.people_dir / a).rmdir()
    (s.people_dir / a).symlink_to(outside)
    with pytest.raises(NoFolder) as e:
        people.folder(a)
    assert e.value.reason == "outside"


def test_folder_refuses_a_link_to_another_person(s, people):
    a = people.create("あ")
    b = people.create("い")
    (s.people_dir / a).rmdir()
    (s.people_dir / a).symlink_to(s.people_dir / b)
    with pytest.raises(NoFolder) as e:
        people.folder(a)
    assert e.value.reason == "outside"
    assert people.folder(b) == s.people_dir / b


def test_folder_refuses_when_people_dir_is_a_link(tmp_path, s, people):
    a = people.create("あ")
    moved = tmp_path / "moved"
    s.people_dir.rename(moved)
    s.people_dir.symlink_to(moved)
    with pytest.raises(NoFolder) as e:
        people.folder(a)
    assert e.value.reason == "outside"


def test_broken_ledger_is_an_error_not_an_open_door(s, people):
    a = people.create("あ")
    assert people.is_open(a)
    s.people_file.write_text("{broken", "utf-8")
    with pytest.raises(P.PeopleError):
        people.is_open(a)


# ---- 消す順


def _boom(*a, **k):
    raise RuntimeError("止めた")


def _setup(s, people, tokens):
    a = people.create("あい")
    other = people.create("あい")  # 同じ呼び名の別の人
    (people.folder(a) / "fields").mkdir()
    (people.folder(a) / "fields" / "x.md").write_text("記録", "utf-8")
    app = tokens.issue(a, "app", ["write"])
    conn, ref = tokens.issue_connection(a, ["read"], "claude-client")
    keep = tokens.issue(other, "app", ["write"])
    add_key(s, a, "cred-a")
    add_key(s, other, "cred-o")
    return a, other, (app, conn, ref), keep


def test_delete_runs_in_order_and_keeps_only_the_mark(s, people, tokens):
    a, other, (app, _conn, _ref), keep = _setup(s, people, tokens)
    seen = []

    def wait(pid):
        # (c) の時: 閉じていて、token とパスキーはもう取り消してあり、フォルダーはまだ在る
        seen.append(pid)
        assert not people.is_open(pid)
        assert tokens.check(app, "app") is None
        assert all(k.get("person") != pid for k in PK.load(s.passkeys_file))
        assert (s.people_dir / pid).is_dir()

    people.delete_person(a, tokens, s.passkeys_file, wait=wait)
    assert seen == [a]
    assert not (s.people_dir / a).exists()
    assert people.get(a).keys() == {"state", "deleted"}
    raw = s.people_file.read_text("utf-8")
    assert "あい" in raw  # 別の人の呼び名は残る
    assert json.loads(raw)["people"][a] == people.get(a)
    # 別の人には何も起きない
    assert people.is_open(other) and people.folder(other).is_dir()
    assert tokens.check(keep, "app") is not None
    assert PK.PasskeyBook(s.passkeys_file).find("cred-o")[0] is not None
    with pytest.raises(NoFolder) as e:
        people.delete_person(a, tokens, s.passkeys_file)
    assert e.value.reason == "deleted"


def test_after_the_closed_mark_nothing_opens(s, people, tokens, monkeypatch):
    """(a) の後、(b) の前に止まった: token もパスキーもファイルの上では生きているが、門は断る。"""
    a, other, (app, conn, ref), keep = _setup(s, people, tokens)
    monkeypatch.setattr(tokens, "forget_person", _boom)
    with pytest.raises(RuntimeError):
        people.delete_person(a, tokens, s.passkeys_file)
    monkeypatch.undo()
    assert people.get(a)["state"] == "closed"
    assert PK.PasskeyBook(s.passkeys_file).find("cred-a")[0] is not None  # 取り消す前
    book = PK.PasskeyBook(s.passkeys_file)
    assert people.passkey(book, "cred-a") == (None, "closed")
    assert people.passkey(book, "cred-o")[0]["person"] == other
    assert people.passkey(book, "nothing") == (None, "unknown")
    assert tokens.check(app, "app") is None
    assert tokens.check(conn, "connector") is None
    assert tokens.use_refresh(ref) is None
    with pytest.raises(NoFolder):
        people.folder(a)
    with pytest.raises(TokenError):
        tokens.issue(a, "app", ["write"])
    # 起きた時に続きから
    assert people.resume_deletions(tokens, s.passkeys_file) == [a]
    assert people.get(a)["state"] == "deleted" and not (s.people_dir / a).exists()
    assert a not in s.passkeys_file.read_text("utf-8") and a not in s.tokens_file.read_text("utf-8")
    assert people.is_open(other) and tokens.check(keep, "app") is not None


def test_resume_after_stopping_while_removing_the_folder(s, people, tokens, monkeypatch):
    a, other, _, _ = _setup(s, people, tokens)
    monkeypatch.setattr(P.shutil, "rmtree", _boom)
    with pytest.raises(RuntimeError):
        people.delete_person(a, tokens, s.passkeys_file)
    monkeypatch.undo()
    assert people.get(a)["state"] == "closed" and (s.people_dir / a).is_dir()
    assert people.resume_deletions(tokens, s.passkeys_file) == [a]
    assert not (s.people_dir / a).exists() and people.get(a)["state"] == "deleted"
    assert people.resume_deletions(tokens, s.passkeys_file) == []
    assert people.folder(other).is_dir()


def test_delete_removes_only_the_link_not_what_it_points_to(tmp_path, s, people, tokens):
    a = people.create("あ")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("残る", "utf-8")
    (s.people_dir / a).rmdir()
    (s.people_dir / a).symlink_to(outside)
    people.delete_person(a, tokens, s.passkeys_file)
    assert not (s.people_dir / a).exists() and (outside / "keep.txt").exists()


def test_delete_unknown_or_bad_id(s, people, tokens):
    with pytest.raises(NoFolder):
        people.delete_person("z" * 16, tokens, s.passkeys_file)
    with pytest.raises(NoFolder):
        people.delete_person("../etc", tokens, s.passkeys_file)


# ---- 置ける量


def test_usage_counts_regular_files_only(tmp_path, s, people):
    a = people.create("あ")
    f = people.folder(a)
    (f / "a.jpg").write_bytes(b"x" * 100)
    (f / "d").mkdir()
    (f / "d" / "b.jpg").write_bytes(b"y" * 50)
    big = tmp_path / "big"
    big.write_bytes(b"z" * 10_000)
    (f / "link").symlink_to(big)
    (f / "dirlink").symlink_to(tmp_path)
    assert people.usage(a) == 150


def test_can_store_quota_and_disk_floor(tmp_path):
    s = hold(tmp_path, quota_bytes=1000, disk_floor_bytes=500)
    free = {"n": 10_000}
    people = People(s, disk_free=lambda: free["n"])
    a = people.create("あ")
    b = people.create("い")
    (people.folder(a) / "x").write_bytes(b"x" * 900)
    assert people.can_store(a, 100) is None
    assert people.can_store(a, 101) == P.FULL_QUOTA
    assert people.can_store(b, 1000) is None
    free["n"] = 600  # 下限 500 まで 100
    assert people.can_store(b, 100) is None
    assert people.can_store(b, 101) == P.FULL_DISK
    free["n"] = 400  # 下限を切った: 誰も置けない
    assert people.can_store(a, 0) == P.FULL_DISK
    assert people.can_store(b, 0) == P.FULL_DISK
    with pytest.raises(ValueError):
        people.can_store(a, -1)


def test_default_disk_free_reads_the_root(s):
    n = People(s).disk_free()
    assert isinstance(n, int) and n > 0


# ---- 消した人の跡（§5.27 の 29 の (e)）


def test_delete_leaves_no_trace_in_the_ledgers(s, people, tokens):
    a = people.create("けすひと")
    other = people.create("のこるひと")
    tokens.issue(a, "app", ["write"])
    tokens.issue_connection(a, ["read"], "claude-client-a")
    keep = tokens.issue(other, "app", ["write"])
    PK.add(s.passkeys_file, "けすひと", ["read"], "cred-a", "pk-secret-a", 0, PK.person_handle(a), person=a)
    add_key(s, other, "cred-o", name="のこるひと")
    PK.add(s.passkeys_file, "公開の人", ["member"], "cred-p", "pk-public", 0, "dXNlcg")  # person 無し
    people.delete_person(a, tokens, s.passkeys_file)
    for f in (s.passkeys_file, s.tokens_file, s.people_file):
        text = f.read_text("utf-8")
        assert "けすひと" not in text and "pk-secret-a" not in text and "claude-client-a" not in text
        assert PK.person_handle(a) not in text
    assert a not in s.passkeys_file.read_text("utf-8") and a not in s.tokens_file.read_text("utf-8")
    assert json.loads(s.people_file.read_text("utf-8"))["people"][a].keys() == {"state", "deleted"}
    assert tokens.check(keep, "app") is not None
    assert {k["id"] for k in PK.load(s.passkeys_file)} == {"cred-o", "cred-p"}


def test_forget_functions(s, people, tokens):
    a = people.create("あ")
    b = people.create("い")
    add_key(s, a, "k1")
    add_key(s, a, "k2")
    add_key(s, b, "k3")
    PK.add(s.passkeys_file, "公開", ["member"], "k4", "pk", 0, "dXNlcg")
    assert PK.forget(s.passkeys_file, a) == 2
    assert {k["id"] for k in PK.load(s.passkeys_file)} == {"k3", "k4"}
    assert PK.forget(s.passkeys_file, a) == 0
    with pytest.raises(PK.PasskeyError):
        PK.forget(s.passkeys_file, "")
    ta = tokens.issue(a, "app", ["write"])
    _, ra = tokens.issue_connection(a, ["read"], "c1")
    first = tokens.use_refresh(ra)
    tb = tokens.issue(b, "app", ["write"])
    assert tokens.forget_person(a) == 5
    assert tokens._grace == {}  # 30 秒の間の組も捨てた
    assert tokens.check(ta, "app") is None and tokens.use_refresh(ra) is None
    assert tokens.check(first[0], "connector") is None
    assert tokens.check(tb, "app") is not None
    assert tokens.forget_person(a) == 0


# ---- 止める（§5.27 の 12）


def test_suspend_closes_everything_and_unsuspend_reopens(s, people, tokens):
    a, other, (app, conn, ref), keep = _setup(s, people, tokens)
    book = PK.PasskeyBook(s.passkeys_file)
    people.suspend(a)
    assert people.get(a)["state"] == "suspended" and not people.is_open(a)
    with pytest.raises(NoFolder) as e:
        people.folder(a)
    assert e.value.reason == "suspended"
    with pytest.raises(NoFolder):
        people.can_store(a, 1)
    assert tokens.check(app, "app") is None and tokens.check(conn, "connector") is None
    assert tokens.check(ref, "refresh") is None and tokens.use_refresh(ref) is None
    assert people.passkey(book, "cred-a") == (None, "suspended")
    with pytest.raises(TokenError):
        tokens.issue(a, "app", ["write"])
    # 中身は消さない。消す途中とは別なので、起きた時の続きでも消えない
    assert (s.people_dir / a / "fields" / "x.md").exists()
    assert people.resume_deletions(tokens, s.passkeys_file) == []
    # 別の人は開いたまま
    assert people.folder(other).is_dir() and tokens.check(keep, "app") is not None
    people.suspend(a)  # 二度目は何もしない
    people.unsuspend(a)
    assert people.is_open(a) and "suspended" not in people.get(a)
    assert people.folder(a).is_dir()
    assert tokens.check(app, "app") is not None and tokens.check(conn, "connector") is not None
    assert people.passkey(book, "cred-a")[0]["person"] == a
    assert tokens.use_refresh(ref) is not None
    people.unsuspend(a)  # 開いている人には何もしない


def test_suspend_refusals_and_deleting_a_suspended_person(s, people, tokens):
    a = people.create("あ")
    b = people.create("い")
    with pytest.raises(NoFolder) as e:
        people.suspend("z" * 16)
    assert e.value.reason == "unknown"
    with pytest.raises(NoFolder) as e:
        people.suspend("../x")
    assert e.value.reason == "form"
    people.suspend(a)
    people.delete_person(a, tokens, s.passkeys_file)
    assert people.get(a)["state"] == "deleted" and not (s.people_dir / a).exists()
    for f in (people.suspend, people.unsuspend):
        with pytest.raises(NoFolder) as e:
            f(a)
        assert e.value.reason == "deleted"
    people.unsuspend(b)  # 開いている人には何もしない
    assert people.is_open(b)
