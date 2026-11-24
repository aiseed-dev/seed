"""audit.add は最後の行だけを読んで足す（記録が長くなっても全部は読まない）。連番と連鎖と署名は前と同じ。"""

import itertools
import json
import os

import pytest

from kagi import audit


@pytest.fixture
def key(tmp_path, monkeypatch):
    p = tmp_path / "log-key"
    p.write_bytes(b"test-only-key-not-a-secret-000002")
    os.chmod(p, 0o600)
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.setenv("KAGI_LOG_KEY_FILE", str(p))
    return audit.find_key()


def recs(path):
    return [json.loads(x) for x in path.read_text("utf-8").splitlines() if x.strip()]


def test_empty_file_starts_at_one(tmp_path, key):
    log = tmp_path / "audit.log"
    log.write_bytes(b"")
    assert audit.add(log, key, "a", "x", "一") == 1
    (r,) = recs(log)
    assert r["seq"] == 1 and r["prev"] == audit.GENESIS
    assert audit.verify(log, key) == (1, [])


def test_long_file_chains_and_verifies(tmp_path, key):
    log = tmp_path / "audit.log"
    for i in range(400):  # 読む塊（8 KiB）より長く。長い文字の行も混ぜる
        audit.add(log, key, "人", "act", ("長い" * 300 if i % 50 == 0 else f"行 {i}"))
    assert log.stat().st_size > 64 * 1024
    rs = recs(log)
    assert [r["seq"] for r in rs] == list(range(1, 401))
    assert all(b["prev"] == a["hash"] for a, b in itertools.pairwise(rs))
    assert audit.verify(log, key) == (400, [])


def test_blank_lines_at_the_end_are_skipped(tmp_path, key):
    log = tmp_path / "audit.log"
    audit.add(log, key, "a", "x", "一")
    with open(log, "a", encoding="utf-8") as f:
        f.write("\n\n   \n")
    assert audit.add(log, key, "a", "x", "二") == 2
    assert audit.verify(log, key)[1] == []


def test_no_trailing_newline_starts_a_fresh_line(tmp_path, key):
    log = tmp_path / "audit.log"
    audit.add(log, key, "a", "x", "一")
    log.write_bytes(log.read_bytes().rstrip(b"\n"))
    assert audit.add(log, key, "a", "x", "二") == 2
    assert [r["detail"] for r in recs(log)] == ["一", "二"]
    assert audit.verify(log, key) == (2, [])


def test_unreadable_last_line_is_not_appended_to(tmp_path, key):
    log = tmp_path / "audit.log"
    audit.add(log, key, "a", "x", "一")
    with open(log, "a", encoding="utf-8") as f:
        f.write("これは記録の行ではない\n")
    before = log.read_bytes()
    with pytest.raises(ValueError, match="最後の行"):
        audit.add(log, key, "a", "x", "二")
    assert log.read_bytes() == before
    # JSON でも欄が無い、並びの行も同じ
    for bad in ('{"seq": 1}\n', "[1, 2]\n"):
        log.write_text(bad, encoding="utf-8")
        with pytest.raises(ValueError):
            audit.add(log, key, "a", "x", "二")


def test_last_lines_reads_only_the_end(tmp_path):
    p = tmp_path / "f"
    p.write_bytes(b"".join(f"{i}\n".encode() for i in range(10_000)))
    with open(p, "rb") as f:
        assert audit.last_lines(f, 3, chunk=7) == [b"9997", b"9998", b"9999"]
        assert audit.last_lines(f, 1) == [b"9999"]
    p.write_bytes(b"")
    with open(p, "rb") as f:
        assert audit.last_lines(f, 5) == []
    p.write_bytes("一行だけ".encode())
    with open(p, "rb") as f:
        assert audit.last_lines(f, 5, chunk=2) == ["一行だけ".encode()]
