"""手引きは --system-prompt-file の一時のファイルで渡す（検-044 の W-1）。出力と入力は utf-8（W-5）。

Windows の命令の行の上限（32,767 字）を超えないように、手引きを引数に入れない。一時のファイルは毎回違う名で、
ほかの利用者が読めない許可で作り、走り終えたら（誤りで止まった時も）消す。本物の claude は呼ばない。
"""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from seed import local
from seed.records import Folder, Observation

LONG = "手引き" * 20000  # 60,000 字。引数なら Windows の上限を超える


def fake_claude(tmp_path: Path) -> Path:
    """--system-prompt-file の道と中身と許可を seen.json に残し、json で答える偽の claude。"""
    script = tmp_path / "claude"
    seen = tmp_path / "seen.json"
    script.write_text(
        "#!" + sys.executable + "\n"
        "import json, os, stat, sys\n"
        "a = sys.argv[1:]\n"
        "p = a[a.index('--system-prompt-file') + 1]\n"
        "body = open(p, encoding='utf-8').read()\n"
        "mode = stat.S_IMODE(os.stat(p).st_mode)\n"
        f"open({str(seen)!r}, 'w', encoding='utf-8').write(json.dumps("
        "{'args': a, 'path': p, 'body': body, 'mode': mode, 'stdin': sys.stdin.read()}, ensure_ascii=False))\n"
        "print(json.dumps({'type': 'result', 'is_error': False, 'result': 'はい、読みました',"
        " 'structured_output': {'lines': [{'key': 'overall', 'text': '草', 'confidence': 0.8}]},"
        " 'modelUsage': {'m': {}}}, ensure_ascii=False))\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


def seen(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "seen.json").read_text(encoding="utf-8"))


def test_command_keeps_the_handbook_out_of_argv():
    cmd = local._command("claude", "依頼", LONG, {"type": "object"}, None, None)
    assert "--system-prompt" not in cmd and "--system-prompt-file" in cmd
    assert all(LONG not in a for a in cmd)
    assert cmd.system == LONG and cmd.text == "依頼"
    assert sum(len(a) for a in cmd) < 32767


def test_talk_command_keeps_the_handbook_out_of_argv():
    cmd = local.talk_command("claude", "こんにちは", LONG, None)
    assert "--system-prompt" not in cmd and "--system-prompt-file" in cmd
    assert cmd.system == LONG and all(LONG not in a for a in cmd)


def test_run_writes_a_private_file_and_removes_it(tmp_path):
    exe = fake_claude(tmp_path)
    cmd = local._command(str(exe), "依頼の文", LONG, {"type": "object"}, None, None)
    data = local._run(cmd, tmp_path, 30)
    got = seen(tmp_path)
    assert got["body"] == LONG and got["stdin"] == "依頼の文"
    if os.name != "nt":
        assert got["mode"] == 0o600
    assert not Path(got["path"]).exists()  # 走り終えたら消す
    assert got["path"] in cmd  # 本当に渡した引数
    assert data["result"] == "はい、読みました"


def test_each_run_gets_a_new_name(tmp_path):
    exe = fake_claude(tmp_path)
    paths = []
    for _ in range(2):
        local._run(local._command(str(exe), "u", "s", {}, None, None), tmp_path, 30)
        paths.append(seen(tmp_path)["path"])
    assert paths[0] != paths[1]


@pytest.mark.parametrize("err", [OSError("no exe"), subprocess.TimeoutExpired("claude", 1)])
def test_file_is_removed_when_the_run_fails(tmp_path, monkeypatch, err):
    made = []

    def boom(args, **kw):
        p = args[args.index("--system-prompt-file") + 1]
        made.append(p)
        assert Path(p).read_text(encoding="utf-8") == "手引き"
        raise err

    monkeypatch.setattr(local.subprocess, "run", boom)
    with pytest.raises(local.LocalError):
        local._run(local._command("claude", "u", "手引き", {}, None, None), tmp_path, 1)
    assert made and not Path(made[0]).exists()


def test_run_reads_and_writes_utf8(tmp_path, monkeypatch):
    kw_seen = {}

    def run(args, **kw):
        kw_seen.update(kw)
        return subprocess.CompletedProcess(args, 0, stdout='{"result": "x"}', stderr="")

    monkeypatch.setattr(local.subprocess, "run", run)
    local._run(local._command("claude", "依頼", "s", {}, None, None), tmp_path, 1)
    assert kw_seen["encoding"] == "utf-8" and kw_seen["errors"] == "replace"
    assert kw_seen["input"] == "依頼"


def test_broken_bytes_do_not_stop_the_reading(tmp_path):
    """cp932 などの読めないバイトが混じっても、UnicodeDecodeError で止まらない。"""
    script = tmp_path / "claude"
    script.write_text(
        "#!" + sys.executable + "\n"
        "import sys\n"
        "sys.stdin.read()\n"
        "sys.stdout.buffer.write('{\"result\": \"はい\"}'.encode('utf-8'))\n"
        "sys.stderr.buffer.write(b'\\x82\\xa0\\xff')\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    data = local._run(local._command(str(script), "u", "s", {}, None, None), tmp_path, 30)
    assert data["result"] == "はい"


def test_write_raw_records_the_real_arguments(tmp_path):
    exe = fake_claude(tmp_path)
    cmd = local._command(str(exe), "依頼", "手引き", {}, None, None)
    data = local._run(cmd, tmp_path, 30)
    folder = Folder(tmp_path / "rec")
    obs = Observation(date="2026-11-05", time="14:21:07", language="ja")
    local.write_raw(tmp_path / "raw", folder, obs, "手引き", "依頼", cmd, data)
    meta = json.loads((tmp_path / "raw" / "meta.json").read_text(encoding="utf-8"))
    assert meta["command"] == list(cmd)
    assert seen(tmp_path)["path"] in meta["command"]
    assert (tmp_path / "raw" / "system.md").read_text(encoding="utf-8") == "手引き"
