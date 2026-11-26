"""検-044 の W-2: fcntl の無い所（Windows）でも、kagi の記録（audit）を読み込めて、一行足せる。

Linux の上では、import fcntl が ImportError になる様に見せて試す。msvcrt は偽の物を差し込む。
Windows の実機では試していない。
"""

import builtins
import importlib
import json
import logging
import os
import sys

import pytest

KEY = b"nofcntl-test-key-not-a-secret-01"


@pytest.fixture
def audit_without_fcntl(monkeypatch):
    real = builtins.__import__

    def fake_import(name, *a, **k):
        if name == "fcntl":
            raise ImportError("no fcntl here")
        return real(name, *a, **k)

    monkeypatch.delitem(sys.modules, "fcntl", raising=False)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    saved = sys.modules.pop("kagi.audit", None)
    try:
        mod = importlib.import_module("kagi.audit")
        yield mod
    finally:
        sys.modules.pop("kagi.audit", None)
        if saved is not None:
            sys.modules["kagi.audit"] = saved


def test_import_and_add_without_fcntl(audit_without_fcntl, tmp_path, caplog):
    audit = audit_without_fcntl
    assert audit.fcntl is None
    keyf = tmp_path / "key"
    keyf.write_bytes(KEY)
    keyf.chmod(0o600)
    key = audit.find_key({"KAGI_LOG_KEY_FILE": str(keyf)})
    log = tmp_path / "audit.log"
    with caplog.at_level(logging.WARNING):
        assert audit.add(log, key, "me", "x", "一") == 1
        assert audit.add(log, key, "me", "x", "二") == 2
    n, fails = audit.verify(log, key)
    assert n == 2 and fails == []
    assert [json.loads(x)["detail"] for x in log.read_text("utf-8").splitlines()] == ["一", "二"]
    # 警告は一度だけ
    warns = [r for r in caplog.records if "fcntl" in r.getMessage() or "プロセスをまたぐ" in r.getMessage()]
    assert len(warns) == 1


class FakeMsvcrt:
    LK_LOCK, LK_UNLCK, LK_NBLCK = 1, 0, 2

    def __init__(self):
        self.calls = []

    def locking(self, fd, mode, n):
        self.calls.append((mode, n, os.lseek(fd, 0, os.SEEK_CUR)))


def test_msvcrt_lock_used_when_no_fcntl(monkeypatch, tmp_path, caplog):
    fake = FakeMsvcrt()
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    real = builtins.__import__

    def fake_import(name, *a, **k):
        if name == "fcntl":
            raise ImportError("no fcntl here")
        return real(name, *a, **k)

    monkeypatch.delitem(sys.modules, "fcntl", raising=False)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    saved = sys.modules.pop("kagi.audit", None)
    try:
        audit = importlib.import_module("kagi.audit")
        assert audit.fcntl is None and audit.msvcrt is fake
        keyf = tmp_path / "key"
        keyf.write_bytes(KEY)
        key = audit.find_key({"KAGI_LOG_KEY_FILE": str(keyf)})
        log = tmp_path / "audit.log"
        with caplog.at_level(logging.WARNING):
            for i in range(3):
                assert audit.add(log, key, "me", "x", f"行 {i}") == i + 1
        # 一行ごとに、頭の 1 バイトを錠にして（位置 0 で）、外す
        assert fake.calls == [(fake.LK_LOCK, 1, 0), (fake.LK_UNLCK, 1, 0)] * 3
        assert not [r for r in caplog.records if "fcntl" in r.getMessage()]
        n, fails = audit.verify(log, key)
        assert n == 3 and fails == []
    finally:
        sys.modules.pop("kagi.audit", None)
        if saved is not None:
            sys.modules["kagi.audit"] = saved
