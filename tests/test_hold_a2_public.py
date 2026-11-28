# SPDX-License-Identifier: AGPL-3.0-or-later
"""私的な名の代わりの公開の関数（HoldTokens.apps、passkey.remove、write_json の親の fsync）。A2。"""

from __future__ import annotations

import os
import stat

from seed.hold import write_json
from seed.hold.people import People
from seed.hold.settings import HoldSettings
from seed.hold.tokens import APP, HoldTokens
from seed.server import passkey as PK


def _setup(tmp_path):
    root = tmp_path / "hold"
    root.mkdir()
    s = HoldSettings(root=root)
    people = People(s, disk_free=lambda: 10**12)
    return s, people, HoldTokens(s, people)


def test_apps_lists_only_live_app_rows_of_the_person(tmp_path):
    _s, people, tokens = _setup(tmp_path)
    a, b = people.create("あ"), people.create("び")
    t1 = tokens.issue(a, APP, ["write"])
    t2 = tokens.issue(a, APP, ["write"])
    tokens.issue(b, APP, ["write"])
    tokens.issue_connection(a, ["read"], "client-a")
    rows = tokens.apps(a)
    assert len(rows) == 2 and all(set(r) == {"id", "created", "last_used"} for r in rows)
    text = repr(rows)
    assert t1 not in text and t2 not in text and "sha256" not in text
    tokens.revoke(rows[0]["id"], person=b)  # ほかの人は取り消せない
    assert len(tokens.apps(a)) == 2
    tokens.revoke(rows[0]["id"], person=a)
    assert [r["id"] for r in tokens.apps(a)] == [rows[1]["id"]]
    assert tokens.check(t2, APP) is not None


def test_passkey_remove_takes_one_key_of_that_person_only(tmp_path):
    path = tmp_path / "passkeys.json"
    for cred, person in (("k1", "p1"), ("k2", "p1"), ("k3", "p2")):
        PK.add(path, "n", ["read"], cred, "pk", 0, PK.person_handle(person), person=person)
    assert PK.remove(path, "k3", "p1") is False  # ほかの人の鍵
    assert PK.remove(path, "nope", "p1") is False
    assert PK.remove(path, "k1", "p1") is True
    assert PK.remove(path, "k1", "p1") is False  # もう外した
    live = {k["id"]: PK.live(k) for k in PK.load(path)}
    assert live == {"k1": False, "k2": True, "k3": True}


def test_write_json_syncs_the_parent_after_replacing(tmp_path, monkeypatch):
    synced = []
    real = os.fsync

    def spy(fd):
        synced.append(stat.S_ISDIR(os.fstat(fd).st_mode))
        return real(fd)

    monkeypatch.setattr(os, "fsync", spy)
    write_json(tmp_path / "a.json", {"x": 1})
    assert synced == [False, True]  # ファイル、その後に親
