# SPDX-License-Identifier: AGPL-3.0-or-later
"""台帳とパスキーのファイルを同時に書き直しても、取り消しが消えず、ファイルが壊れない（置き場の鍵と一時の名）。"""

import json
import multiprocessing
import sys
import threading

import pytest

from seed.server import gate
from seed.server import passkey as PK

N = 16


def _run_all(fns):
    start = threading.Barrier(len(fns))
    errors = []

    def wrap(fn):
        start.wait()
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=wrap, args=(f,)) for f in fns]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert not errors, errors


def _check_ledger(ledger, revoked, added):
    rows = {r["name"]: r["state"] for r in gate.rows(ledger)}  # 読めなければここで落ちる
    for n in revoked:
        assert rows[n] == "revoked", n
    for n in added:
        assert rows[n] == "live", n
    assert not list(ledger.parent.glob("*.tmp"))


@pytest.mark.parametrize("no_flock", [False, True])
def test_threads_revoke_and_add_without_losing_either(tmp_path, monkeypatch, no_flock):
    if no_flock:  # flock の無い所（Windows）は process の中の鍵で
        monkeypatch.setattr(gate, "fcntl", None)
    ledger = tmp_path / "etc" / "tokens.json"
    for i in range(N):
        gate.add(ledger, f"r{i}", ["member"], 30)
    fns = [lambda i=i: gate.revoke(ledger, f"r{i}") for i in range(N)]
    fns += [lambda i=i: gate.add(ledger, f"a{i}", ["buyer"], 30) for i in range(N)]
    fns += [lambda i=i: gate.add(ledger, f"p{i}", ["member"], 30, via=gate.VIA_PASSKEY) for i in range(4)]
    fns += [
        lambda: gate.revoke_passkey_tokens(ledger, "nobody"),
        lambda: gate.revoke_all(ledger, "keep", app="other"),
    ]
    _run_all(fns)
    rows = {r["name"]: r["state"] for r in gate.rows(ledger)}
    assert len(rows) == 2 * N + 4
    assert all(st == "revoked" for n, st in rows.items() if n.startswith("r"))
    assert not list(ledger.parent.glob("*.tmp"))


def _proc_add(ledger, i):
    gate.add(ledger, f"a{i}", ["buyer"], 30)


def _proc_revoke(ledger, i):
    gate.revoke(ledger, f"r{i}")


@pytest.mark.skipif(sys.platform == "win32", reason="fork が要る")
def test_processes_revoke_and_add_without_losing_either(tmp_path):
    ledger = tmp_path / "etc" / "tokens.json"
    for i in range(N):
        gate.add(ledger, f"r{i}", ["member"], 30)
    ctx = multiprocessing.get_context("fork")
    procs = [ctx.Process(target=_proc_revoke, args=(ledger, i)) for i in range(N)]
    procs += [ctx.Process(target=_proc_add, args=(ledger, i)) for i in range(N)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(60)
    assert [p.exitcode for p in procs] == [0] * len(procs)
    _check_ledger(ledger, [f"r{i}" for i in range(N)], [f"a{i}" for i in range(N)])


def test_save_uses_a_new_temp_name_and_cleans_up_on_failure(tmp_path, monkeypatch):
    ledger = tmp_path / "tokens.json"
    gate.add(ledger, "a", ["member"], 30)
    names = []
    real = gate.os.open

    def spy(path, *a, **kw):
        if str(path).endswith(".tmp"):
            names.append(str(path))
        return real(path, *a, **kw)

    monkeypatch.setattr(gate.os, "open", spy)
    gate.add(ledger, "b", ["member"], 30)
    gate.add(ledger, "c", ["member"], 30)
    assert len(names) == 2 and len(set(names)) == 2

    def boom(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(gate.json, "dump", boom)
    before = ledger.read_text()
    with pytest.raises(OSError):
        gate.add(ledger, "d", ["member"], 30)
    assert ledger.read_text() == before
    assert not list(tmp_path.glob("*.tmp"))


def test_revoke_says_so_when_the_revoke_did_not_stick(tmp_path, monkeypatch):
    ledger = tmp_path / "tokens.json"
    gate.add(ledger, "a", ["member"], 30)
    monkeypatch.setattr(gate, "save", lambda path, tokens: None)  # 書いたつもりで書けていない
    with pytest.raises(gate.GateError, match="残っていない"):
        gate.revoke(ledger, "a")


# ---- パスキーのファイル


def _key(path, i, name="人"):
    PK.add(path, name, ["member"], f"id-{i}", "pk", 0, "user")


def test_passkey_threads_revoke_add_touch(tmp_path):
    path = tmp_path / "etc" / "passkeys.json"
    for i in range(N):
        _key(path, i, f"r{i}")
    fns = [lambda i=i: PK.revoke(path, f"r{i}") for i in range(N)]
    fns += [lambda i=i: _key(path, 100 + i, f"a{i}") for i in range(N)]
    fns += [lambda i=i: PK.touch(path, f"id-{i}", 5) for i in range(N)]
    _run_all(fns)
    rows = {r["name"]: r["state"] for r in PK.rows(path)}
    assert len(rows) == 2 * N
    assert all(st == "revoked" for n, st in rows.items() if n.startswith("r"))
    assert all(st == "live" for n, st in rows.items() if n.startswith("a"))
    assert all(k["sign_count"] == 5 for k in PK.load(path) if k["name"].startswith("r"))
    assert not list(path.parent.glob("*.tmp"))


def _proc_pk_revoke(path, i):
    PK.revoke(path, f"r{i}")


def _proc_pk_add(path, i):
    _key(path, 100 + i, f"a{i}")


@pytest.mark.skipif(sys.platform == "win32", reason="fork が要る")
def test_passkey_processes_revoke_and_add(tmp_path):
    path = tmp_path / "etc" / "passkeys.json"
    for i in range(N):
        _key(path, i, f"r{i}")
    ctx = multiprocessing.get_context("fork")
    procs = [ctx.Process(target=_proc_pk_revoke, args=(path, i)) for i in range(N)]
    procs += [ctx.Process(target=_proc_pk_add, args=(path, i)) for i in range(N)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(60)
    assert [p.exitcode for p in procs] == [0] * len(procs)
    rows = {r["name"]: r["state"] for r in PK.rows(path)}
    assert all(rows[f"r{i}"] == "revoked" for i in range(N))
    assert all(rows[f"a{i}"] == "live" for i in range(N))
    json.loads(path.read_text())


def test_passkey_revoke_says_so_when_it_did_not_stick(tmp_path, monkeypatch):
    path = tmp_path / "passkeys.json"
    _key(path, 1)
    monkeypatch.setattr(PK, "save", lambda path, keys: None)
    with pytest.raises(PK.PasskeyError, match="残っていない"):
        PK.revoke(path, "人")


def test_passkey_save_cleans_up_on_failure(tmp_path, monkeypatch):
    path = tmp_path / "passkeys.json"
    _key(path, 1)
    before = path.read_text()

    def boom(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(PK.json, "dump", boom)
    with pytest.raises(OSError):
        _key(path, 2)
    assert path.read_text() == before and not list(tmp_path.glob("*.tmp"))


def test_ledger_and_passkeys_in_one_folder_one_after_the_other(tmp_path):
    """登録の書き込み（login.finish_register）の順: 台帳の鍵を外してからパスキーの鍵を取る。待ち続けない。"""
    ledger = tmp_path / "tokens.json"
    code = gate.add(ledger, "来る人", [gate.ENROLL], 7)
    assert gate.mark_enrolled(ledger, gate.code_hash(code))
    _key(tmp_path / "passkeys.json", 1, "来る人")
    assert PK.rows(tmp_path / "passkeys.json")[0]["state"] == "live"
