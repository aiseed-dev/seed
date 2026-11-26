"""アプリと命令の小さい直し（二回目）: 検-044 の W-6、W-7、W-9 と、検-032 の秘密の一時ファイル、動画の頭の値。"""

import os
import struct
import subprocess
from pathlib import Path, PureWindowsPath

import pytest

from seed import bundle, loose, remote, settings

# ---------------------------------------------------------------- W-6 Remote.stop


class Proc:
    """send_signal、terminate、kill、wait を覚える偽の子。"""

    def __init__(self, signal_error=None, wait_error=None):
        self.calls = []
        self.alive = True
        self.signal_error = signal_error
        self.wait_error = wait_error
        self.stdin = self.stdout = None

    def poll(self):
        return None if self.alive else 0

    def send_signal(self, sig):
        self.calls.append("signal")
        if self.signal_error:
            raise self.signal_error

    def terminate(self):
        self.calls.append("terminate")
        self.alive = False

    def kill(self):
        self.calls.append("kill")
        self.alive = False

    def wait(self, timeout=None):
        self.calls.append("wait")
        if self.wait_error and self.alive:
            raise self.wait_error
        return 0


def bare(proc) -> remote.Remote:
    r = remote.Remote.__new__(remote.Remote)
    r.proc = proc
    return r


def test_stop_on_windows_terminates(monkeypatch):
    monkeypatch.setattr(remote.os, "name", "nt")
    p = Proc(signal_error=ValueError("Unsupported signal: 2"))
    bare(p).stop()
    assert "terminate" in p.calls and "signal" not in p.calls and not p.alive


def test_stop_never_raises_and_kills_when_the_signal_fails(monkeypatch):
    """SIGINT を送れない（Windows の ValueError と同じ形）時も、上げずに kill して子を残さない。"""
    monkeypatch.setattr(remote.os, "name", "posix")
    p = Proc(signal_error=ValueError("Unsupported signal: 2"))
    bare(p).stop()
    assert p.calls[0] == "signal" and "kill" in p.calls and not p.alive


def test_stop_kills_after_the_wait(monkeypatch):
    monkeypatch.setattr(remote.os, "name", "nt")
    p = Proc(wait_error=subprocess.TimeoutExpired("claude", 3))
    p.terminate = lambda: p.calls.append("terminate")  # terminate では止まらない
    bare(p).stop()
    assert p.calls[:2] == ["terminate", "wait"] and "kill" in p.calls and not p.alive


# ---------------------------------------------------------------- W-7 と検-032 の秘密のファイル


def test_write_secret_without_fchmod(tmp_path, monkeypatch):
    monkeypatch.delattr(os, "fchmod", raising=False)
    path = tmp_path / "cred" / "credentials.toml"
    settings.write_secret(path, 'token = "x"\n')
    assert path.read_text(encoding="utf-8") == 'token = "x"\n'


def test_write_secret_ignores_a_planted_tmp(tmp_path):
    """前の決まった名（credentials.toml.tmp）にほかの人が symlink を置いても、辿らない。"""
    path = tmp_path / "credentials.toml"
    other = tmp_path / "other.txt"
    other.write_text("ほかの人の物", encoding="utf-8")
    (tmp_path / "credentials.toml.tmp").symlink_to(other)
    settings.write_secret(path, 'token = "x"\n')
    assert other.read_text(encoding="utf-8") == "ほかの人の物"
    assert path.read_text(encoding="utf-8") == 'token = "x"\n' and not path.is_symlink()
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == ["credentials.toml", "credentials.toml.tmp", "other.txt"]  # 一時の物は残さない


def test_write_secret_uses_a_new_name_each_time(tmp_path, monkeypatch):
    names = []
    real = os.open

    def spy(p, flags, *a):
        names.append(Path(p).name)
        assert flags & os.O_EXCL
        return real(p, flags, *a)

    monkeypatch.setattr(os, "open", spy)
    settings.write_secret(tmp_path / "c.toml", "a\n")
    settings.write_secret(tmp_path / "c.toml", "b\n")
    assert len(set(names)) == 2 and all(n.startswith("c.toml.") for n in names)


# ---------------------------------------------------------------- W-9 消す命令


def test_rm_command_on_windows_is_powershell(monkeypatch):
    p = PureWindowsPath(r"C:\Users\a\b'c")
    monkeypatch.setattr(loose.os, "name", "nt")
    assert loose.rm_command(p) == r"Remove-Item -Recurse -LiteralPath 'C:\Users\a\b''c'"


def test_rm_command_elsewhere_is_unchanged(monkeypatch):
    monkeypatch.setattr(loose.os, "name", "posix")
    assert loose.rm_command(Path("/a/b'c")) == "rm -r '/a/b'\\''c'"


# ---------------------------------------------------------------- 検-032 動画の頭の値


def box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(body), kind) + body


def mp4_v1(secs: int) -> bytes:
    """mvhd の版 1（時が 8 バイト）。secs が大きいと、日付にできない。"""
    mvhd = box(b"mvhd", b"\x01\0\0\0" + struct.pack(">QQ", secs, secs) + b"\0" * 88)
    return box(b"ftyp", b"isom\0\0\0\0") + box(b"mdat", b"\0" * 16) + box(b"moov", mvhd)


@pytest.mark.parametrize("secs", [2**64 - 1, 10**12, 253402300799 + 2082844800])
def test_huge_mvhd_time_is_unreadable_not_a_crash(tmp_path, secs):
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(mp4_v1(secs))
    assert "taken" not in bundle.mp4_where(bad)


def test_one_bad_video_does_not_stop_the_rest(tmp_path):
    root = tmp_path / "rec"
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(mp4_v1(2**64 - 1))
    good = tmp_path / "good.mp4"
    good.write_bytes(mp4_v1(3_900_000_000))  # 2027 年ごろ
    placed = [bundle.place_video(root, p) for p in (bad, good)]
    assert all(p.exists() for p in placed)
    assert placed[1].parent.name.startswith("2027-")


# ---------------------------------------------------------------- say と mark は本人の文を一行に


def _observed(seedfolder, photo) -> str:
    from seed import cli

    f = str(seedfolder)
    assert cli.main(["observe", "--folder", f, "--claude-code", str(photo)]) == 0
    return f


@pytest.mark.parametrize("bad", ["北の端\n## Reading\n- overall: 偽", "北の端\r## Data", "北の端 ## Data"])
def test_say_keeps_one_line(seedfolder, photo, bad):
    from seed import cli
    from seed.records import Observation

    f = _observed(seedfolder, photo)
    assert cli.main(["--folder", f, "say", "2026-11-05-142107", "saw", bad]) == 0
    path = seedfolder / "observations" / "2026-11-05-142107.md"
    text = path.read_text(encoding="utf-8")
    heads = [x for x in text.splitlines() if x.startswith("## ")]
    assert heads == ["## Reading (none)", "## Data", "## Record"]
    obs = Observation.read(path)
    assert obs.record[-1].text == " ".join(bad.split())


def test_mark_reason_keeps_one_line(seedfolder, photo):
    from seed import cli
    from seed.records import Line, Observation

    f = _observed(seedfolder, photo)
    path = seedfolder / "observations" / "2026-11-05-142107.md"
    obs = Observation.read(path)
    obs.reread([Line("overall", "草が大半", 0.8)], "claude-code")
    obs.write(path)
    reason = "北側は低い\n## Record\n- did: 偽"
    assert cli.main(["mark", "--folder", f, "2026-11-05-142107", "overall", "wrong", "--reason", reason]) == 0
    obs = Observation.read(path)
    assert obs.reading[0].reason == " ".join(reason.split())
    assert not any(l.text == "偽" for l in obs.record)


# ---------------------------------------------------------------- 手元の claude に渡す写真の道は、フォルダーの中だけ


def test_read_prompt_skips_photos_outside_the_folder(tmp_path):
    from seed import local
    from seed.records import Folder, Observation

    folder = Folder(tmp_path / "seed")
    folder.init()
    obs = Observation(date="2026-11-05", time="14:21:07", language="ja")
    obs.photos = ["../../etc/passwd", "/etc/hosts", "photos/2026-11-05/142107.jpg"]
    text = local.prompt(folder, obs, None)
    assert "/etc/passwd" not in text and "/etc/hosts" not in text
    assert str(folder.root / "photos/2026-11-05/142107.jpg") in text


# ---------------------------------------------------------------- 錨と別名の前書き（yaml.YAMLError）の一つで、全体を止めない

ALIAS = "---\na: &x [1, 2]\nb: *x\n---\n\n## Reading (none)\n(none)\n"


def test_loose_read_front_skips_an_alias_front(tmp_path):
    p = tmp_path / "x.md"
    p.write_text(ALIAS, encoding="utf-8")
    assert loose.read_front(p) == {}


def test_local_plan_skips_an_alias_observation(tmp_path, monkeypatch):
    """計画の依頼に添える観察を読む所。読めない一つは外し、ほかは続ける。"""
    from seed import local
    from seed import records as R
    from seed.records import Folder

    folder = Folder(tmp_path / "seed")
    folder.init()
    (folder.skill).mkdir(parents=True, exist_ok=True)
    (folder.skill / "SKILL.md").write_text("# 手引き\n", encoding="utf-8")
    (folder.skill / local.CHAPTER_PLAN).write_text("# 09 栽培計画\n", encoding="utf-8")
    (folder.observations / "2026-11-05-142107.md").write_text(ALIAS, encoding="utf-8")
    seen = {}

    def run(cmd, cwd, timeout, env=None):
        seen["text"] = cmd.text
        return {"structured_output": {"lines": [{"key": "sow", "text": "播く", "confidence": 0.5}]}}

    monkeypatch.setattr(local, "available", lambda: "claude")
    monkeypatch.setattr(local, "_run", run)
    local.plan(folder, R.Plan.new("ja"))
    assert "text" in seen


def test_talk_open_question_skips_an_alias_observation(tmp_path):
    from types import SimpleNamespace

    from seed.app import talk
    from seed.records import Folder

    folder = Folder(tmp_path / "seed")
    folder.init()
    (folder.observations / "2026-11-05-142107.md").write_text(ALIAS, encoding="utf-8")
    assert talk.open_question(SimpleNamespace(folder=folder), "2026-11-05-142107") is None


def test_say_on_an_alias_observation_says_why(seedfolder, capsys):
    from seed import cli

    obs = seedfolder / "observations"
    obs.mkdir(parents=True)
    (obs / "2026-11-05-142107.md").write_text(ALIAS, encoding="utf-8")
    assert cli.main(["--folder", str(seedfolder), "say", "2026-11-05-142107", "saw", "x"]) == 1
    assert "錨と別名" in capsys.readouterr().err


# PowerShell は ' のほかに ‘ ’ ‚ ‛（U+2018、U+2019、U+201A、U+201B）も一重の引用符として読む。
# PowerShell の上では走らせられないので、出た命令の字の形で、引用が途中で閉じない事を見る
PS_QUOTES = "'\u2018\u2019\u201a\u201b"


def _ps_single_quoted_closes_at_end(cmd: str) -> bool:
    """`… '<中身>'` の引用が、終わりの一字でだけ閉じるか（PowerShell の決まり: 引用符の字は二つ重ねて一字）。"""
    start = cmd.index("'")
    i = start + 1
    while i < len(cmd):
        if cmd[i] in PS_QUOTES:
            if i + 1 < len(cmd) and cmd[i + 1] in PS_QUOTES:
                i += 2
                continue
            return i == len(cmd) - 1
        i += 1
    return False


@pytest.mark.parametrize("ch", list(PS_QUOTES))
def test_rm_command_on_windows_doubles_every_powershell_quote(monkeypatch, ch):
    p = PureWindowsPath(f"C:\\Users\\a\\b{ch}c; Remove-Item C:\\x")
    monkeypatch.setattr(loose.os, "name", "nt")
    cmd = loose.rm_command(p)
    assert cmd.startswith("Remove-Item -Recurse -LiteralPath '")
    assert _ps_single_quoted_closes_at_end(cmd), cmd
    assert ch + ch in cmd
