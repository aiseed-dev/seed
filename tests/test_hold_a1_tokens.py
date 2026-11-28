# SPDX-License-Identifier: AGPL-3.0-or-later
"""預かりの token の台帳（設計書 §5.27 の 15、18）: ハッシュだけ、種類、期限、作り直し、30 秒、取り消し、一覧。"""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from seed.hold import tokens as T
from seed.hold.people import People
from seed.hold.settings import HoldSettings
from seed.hold.tokens import HoldTokens, TokenError


class Clock:
    def __init__(self, t: float = 1_800_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def s(tmp_path) -> HoldSettings:
    (tmp_path / "hold").mkdir()
    return HoldSettings(root=tmp_path / "hold")


@pytest.fixture
def people(s) -> People:
    return People(s, disk_free=lambda: 100 * 1024**3)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def tokens(s, people, clock) -> HoldTokens:
    return HoldTokens(s, people, clock=clock)


@pytest.fixture
def a(people) -> str:
    return people.create("あい")


@pytest.fixture
def b(people) -> str:
    return people.create("あい")


def ledger(s) -> list[dict]:
    return json.loads(s.tokens_file.read_text("utf-8"))["tokens"]


def test_only_hashes_in_the_ledger(s, tokens, a):
    raws = [tokens.issue(a, "app", ["write"])]
    raws += tokens.issue_connection(a, ["read", "write"], "claude-client")
    text = s.tokens_file.read_text("utf-8")
    for raw in raws:
        assert len(raw) >= 43  # 256 bit の base64url
        assert raw not in text
        assert T.token_hash(raw) in text
    assert stat.S_IMODE(s.tokens_file.stat().st_mode) == 0o600
    assert all(not (set(r) & set(T.RAW_FIELDS)) for r in ledger(s))


def test_ledger_with_a_raw_field_is_refused(s, tokens, a):
    tokens.issue(a, "app", ["write"])
    rows = ledger(s)
    rows[0]["token"] = "x"
    s.tokens_file.write_text(json.dumps({"tokens": rows}), "utf-8")
    with pytest.raises(TokenError):
        tokens.check("anything", "app")


def test_kinds_are_kept_apart(tokens, a):
    app = tokens.issue(a, "app", ["write"])
    conn, ref = tokens.issue_connection(a, ["read"], "c1")
    assert tokens.check(app, "app").person == a
    assert tokens.check(conn, "connector").kind == "connector"
    for raw, wrong in (
        (app, "connector"),
        (app, "refresh"),
        (conn, "app"),
        (conn, "refresh"),
        (ref, "connector"),
        (ref, "app"),
    ):
        assert tokens.check(raw, wrong) is None
    assert tokens.check(app, "admin") is None
    assert tokens.check("", "app") is None and tokens.check("nope", "app") is None


def test_info_fields(tokens, a, clock):
    conn, ref = tokens.issue_connection(a, ["read"], "c1")
    i = tokens.check(conn, "connector")
    assert i.scope == frozenset({"read"}) and i.client_id == "c1" and i.family
    assert i.expires_at == int(clock.t) + T.CONNECTOR_TTL and i.created == int(clock.t)
    assert tokens.check(ref, "refresh").family == i.family


def test_default_lives(tokens, a, clock):
    app = tokens.issue(a, "app", [])
    conn, ref = tokens.issue_connection(a, ["read"], "c1")
    assert T.APP_TTL == 30 * 86400 and T.CONNECTOR_TTL == 3600 and T.REFRESH_TTL == 30 * 86400
    clock.t += 3601
    assert tokens.check(conn, "connector") is None
    assert tokens.check(app, "app") is not None and tokens.check(ref, "refresh") is not None
    clock.t += 30 * 86400
    assert tokens.check(app, "app") is None and tokens.check(ref, "refresh") is None
    assert tokens.use_refresh(ref) is None


def test_expired_rows_are_dropped_when_writing(s, tokens, a, clock):
    tokens.issue(a, "app", ["write"], ttl_seconds=10)
    clock.t += 11
    tokens.issue(a, "app", ["write"])
    assert len(ledger(s)) == 1


def test_issue_refusals(tokens, a, people):
    with pytest.raises(TokenError):
        tokens.issue(a, "admin", ["read"])
    with pytest.raises(TokenError):
        tokens.issue(a, "app", ["admin"])
    with pytest.raises(TokenError):
        tokens.issue(a, "connector", ["read"])  # 客の id が無い
    with pytest.raises(TokenError):
        tokens.issue("z" * 16, "app", ["write"])  # 台帳に無い人
    with pytest.raises(TokenError):
        tokens.issue("../x", "app", ["write"])
    with pytest.raises(TokenError):
        tokens.issue(a, "app", ["write"], ttl_seconds=0)


def test_last_used_is_written_but_not_every_time(s, tokens, a, clock):
    app = tokens.issue(a, "app", ["write"])
    assert ledger(s)[0]["last_used"] == ""
    tokens.check(app, "app")
    first = ledger(s)[0]["last_used"]
    assert first
    clock.t += 10
    tokens.check(app, "app")
    assert ledger(s)[0]["last_used"] == first
    clock.t += T.TOUCH_EVERY
    tokens.check(app, "app")
    assert ledger(s)[0]["last_used"] > first


# ---- 作り直し


def test_refresh_rotates(tokens, a):
    conn, ref = tokens.issue_connection(a, ["read"], "c1")
    got = tokens.use_refresh(ref)
    assert got is not None
    conn2, ref2 = got
    assert len({conn, ref, conn2, ref2}) == 4
    assert tokens.check(conn2, "connector").person == a
    assert tokens.check(conn, "connector") is not None  # 前の connector の token は命まで生きる
    got2 = tokens.use_refresh(ref2)
    assert got2 is not None and got2[1] not in (ref, ref2)


def test_refresh_bound_to_the_client(tokens, a):
    _conn, ref = tokens.issue_connection(a, ["read"], "c1")
    assert tokens.use_refresh(ref, client_id="c2") is None
    assert tokens.use_refresh(ref, client_id="c1") is not None


def test_same_new_pair_within_grace(tokens, a, clock):
    _conn, ref = tokens.issue_connection(a, ["read"], "c1")
    first = tokens.use_refresh(ref)
    clock.t += T.GRACE - 1
    assert tokens.check(ref, "refresh") is not None  # 30 秒の内は通す
    assert tokens.use_refresh(ref) == first
    assert tokens.check(first[0], "connector") is not None


def test_reuse_after_grace_revokes_the_family(s, tokens, a, clock):
    conn, ref = tokens.issue_connection(a, ["read"], "c1")
    other_conn, _other_ref = tokens.issue_connection(a, ["read"], "c1")  # 同じ人の別の繋ぎ
    app = tokens.issue(a, "app", ["write"])
    conn2, ref2 = tokens.use_refresh(ref)
    clock.t += T.GRACE + 1
    assert tokens.use_refresh(ref) is None
    for raw, kind in ((conn, "connector"), (conn2, "connector"), (ref2, "refresh")):
        assert tokens.check(raw, kind) is None
    assert tokens.use_refresh(ref2) is None
    # 別の繋ぎとアプリは生きている
    assert tokens.check(other_conn, "connector") is not None
    assert tokens.check(app, "app") is not None


def test_reuse_seen_by_check_also_revokes_the_family(tokens, a, clock):
    _conn, ref = tokens.issue_connection(a, ["read"], "c1")
    conn2, ref2 = tokens.use_refresh(ref)
    clock.t += T.GRACE + 1
    assert tokens.check(ref, "refresh") is None
    assert tokens.check(conn2, "connector") is None and tokens.check(ref2, "refresh") is None


def test_grace_is_memory_only(s, people, tokens, a, clock):
    """再起動（新しい台帳の物）の後は、30 秒の内でも同じ組を返せない（新しい組は台帳に無い）。家族を取り消す。"""
    _conn, ref = tokens.issue_connection(a, ["read"], "c1")
    conn2, ref2 = tokens.use_refresh(ref)
    assert conn2 not in s.tokens_file.read_text() and ref2 not in s.tokens_file.read_text()
    again = HoldTokens(s, people, clock=clock)
    assert again.use_refresh(ref) is None
    assert again.check(conn2, "connector") is None


def test_grace_pair_not_returned_after_revoking(tokens, a, clock):
    _conn, ref = tokens.issue_connection(a, ["read"], "c1")
    first = tokens.use_refresh(ref)
    fam = tokens.check(first[0], "connector").family
    assert tokens.revoke_family(fam) > 0
    assert tokens.use_refresh(ref) is None


# ---- 取り消しと一覧


def test_revoke_person_only_that_person(tokens, a, b):
    ta = tokens.issue(a, "app", ["write"])
    ca, ra = tokens.issue_connection(a, ["read"], "c1")
    tb = tokens.issue(b, "app", ["write"])
    assert tokens.revoke_person(a) == 3
    assert (
        tokens.check(ta, "app") is None
        and tokens.check(ca, "connector") is None
        and tokens.use_refresh(ra) is None
    )
    assert tokens.check(tb, "app").person == b


def test_revoke_row_and_family_guarded_by_person(tokens, a, b):
    ta = tokens.issue(a, "app", ["write"])
    ca, ra = tokens.issue_connection(a, ["read"], "c1")
    i = tokens.check(ta, "app")
    fam = tokens.check(ca, "connector").family
    assert tokens.revoke(i.id, person=b) == 0
    assert tokens.revoke_family(fam, person=b) == 0
    assert tokens.check(ta, "app") is not None and tokens.check(ca, "connector") is not None
    assert tokens.revoke(i.id, person=a) == 1
    assert tokens.check(ta, "app") is None
    assert tokens.revoke_family(fam, person=a) == 2
    assert tokens.check(ca, "connector") is None and tokens.use_refresh(ra) is None
    assert tokens.revoke_family(None) == 0


def test_connectors_list(tokens, a, b, clock):
    ca, ra = tokens.issue_connection(a, ["read"], "c1")
    since = tokens.connectors(a)[0]["since"]
    clock.t += 100
    tokens.check(ca, "connector")
    clock.t += 100
    ca2, ra2 = tokens.use_refresh(ra)
    tokens.issue_connection(a, ["read", "write"], "c2")
    tokens.issue_connection(b, ["read"], "cb")
    tokens.issue(a, "app", ["write"])
    rows = tokens.connectors(a)
    assert [r["client_id"] for r in rows] == ["c1", "c2"]
    assert rows[0]["since"] == since  # 作り直しても繋いだ日時は変わらない
    assert rows[0]["last_used"] > since
    assert rows[1]["scope"] == ["read", "write"]
    text = json.dumps(rows)
    for raw in (ca, ra, ca2, ra2):
        assert raw not in text and T.token_hash(raw) not in text
    tokens.revoke_family(rows[0]["family"], person=a)
    assert [r["client_id"] for r in tokens.connectors(a)] == ["c2"]
    assert [r["client_id"] for r in tokens.connectors(b)] == ["cb"]


def test_ledger_changed_by_another_process_takes_effect(s, people, tokens, a, clock):
    app = tokens.issue(a, "app", ["write"])
    assert tokens.check(app, "app") is not None
    HoldTokens(s, people, clock=clock).revoke_person(a)
    assert tokens.check(app, "app") is None


def test_ledger_path_is_fixed(s, tokens, a):
    tokens.issue(a, "app", ["write"])
    assert tokens.path == s.root / "tokens.json" and Path(s.tokens_file).exists()
