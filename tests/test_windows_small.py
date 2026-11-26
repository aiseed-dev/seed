"""検-044 の残り（Windows）。Linux の上で見られる所だけ。

- claude と git の子の出力は utf-8 で読む（Windows の既定 cp932 などで読まない）。
- 書く文字のファイルは、Windows でも改行が \\n のまま（newline="\\n"）。
"""

import pathlib
import subprocess

import pytest

from seed import index, ready, remote, update


class _Proc:
    def __init__(self, *a, **k):
        self.stdout = None
        self.stdin = None
        self.returncode = 0

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0


@pytest.fixture
def seen(monkeypatch):
    calls = []

    def run(cmd, **k):
        calls.append(k)
        return subprocess.CompletedProcess(cmd, 0, "{}", "")

    def popen(cmd, **k):
        calls.append(k)
        return _Proc()

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(remote.atexit, "register", lambda f: None)
    monkeypatch.setattr(ready.atexit, "register", lambda f: None)
    return calls


def _utf8(k):
    return k.get("text") and k.get("encoding") == "utf-8" and k.get("errors") == "replace"


def test_claude_children_read_utf8(seen, tmp_path, monkeypatch):
    monkeypatch.setattr(remote.local, "command", lambda: "claude")
    remote.Remote.start(tmp_path, "畑")
    ready.logged_in("claude")
    ready.start_login("claude")
    assert len(seen) == 3 and all(_utf8(k) for k in seen), seen


def test_git_reads_utf8(seen, tmp_path):
    update._run(["git", "status"], tmp_path)
    assert _utf8(seen[0]), seen


@pytest.fixture
def newlines(monkeypatch):
    got = []
    orig = pathlib.Path.write_text

    def spy(self, data, encoding=None, errors=None, newline=None):
        got.append((self.name, newline))
        return orig(self, data, encoding=encoding, errors=errors, newline=newline)

    monkeypatch.setattr(pathlib.Path, "write_text", spy)
    return got


def test_index_writes_lf(tmp_path, newlines):
    (tmp_path / "public").mkdir()
    index.write_index(tmp_path / "public", tmp_path / "connections")
    # 索引は records.write_atomic で bytes のまま書く（検-062。改行を変える所が無いので、Windows でも \n）
    raw = (tmp_path / "public" / "index.json").read_bytes()
    assert b"\n" in raw and b"\r\n" not in raw
    assert all(n == "\n" for _, n in newlines), newlines


def test_site_writes_lf(tmp_path, newlines):
    pytest.importorskip("fastapi")
    from seed.server import pages
    from seed.server.settings import Settings

    st = Settings(
        api_key="k",
        public_dir=tmp_path / "public",
        daily_usd=1.0,
        daily_reads=1,
        per_token_reads=1,
        per_ip_reads=1,
        model="m",
        skill_dir=tmp_path / "no-skill",
    )
    pages.write_site(st)
    names = {n for n, _ in newlines}
    assert {"index.html", "index.json", "robots.txt"} <= names, newlines
    assert all(n == "\n" for _, n in newlines), newlines
