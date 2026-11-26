"""検-027: 新しい機械に入れる手順は、preseed だけを置いたフォルダーを道入りで渡し、sha256 を出す。"""

import datetime as dt
import hashlib
import shlex

from test_kagi_machine import KEY_A, table_text

from kagi import install, machine


def _write(tmp_path, out=None):
    pub = tmp_path / "a.pub"
    pub.write_text(KEY_A + "\n")
    d = tmp_path / "k"
    d.mkdir()
    t = machine.parse_table(table_text(str(pub)))
    return d, install.write(d, t, "box", out, dt.date(2026, 11, 7))


def _serve_line(steps: str) -> str:
    (line,) = [ln for ln in steps.splitlines() if "http.server" in ln]
    return line


def test_preseed_alone_in_its_folder_and_named_by_path(tmp_path):
    d, paths = _write(tmp_path)
    pre = next(p for p in paths if p.name == "preseed.cfg")
    serve = pre.parent
    # preseed だけのフォルダー（手順、firstboot、作業の場所の物は入らない）
    assert [p.name for p in serve.iterdir()] == ["preseed.cfg"]
    assert serve != d and d not in [serve] and serve.is_absolute()
    steps = next(p for p in paths if p.name == "手順.md").read_text("utf-8")
    line = _serve_line(steps)
    cmd = line.split("`")[1]
    args = shlex.split(cmd)
    assert args[:3] == ["python3", "-m", "http.server"]
    assert args[args.index("--directory") + 1] == str(serve)
    assert "--bind <この PC の LAN の番地>" in cmd
    assert "8000" in args
    # sha256 を一行
    want = hashlib.sha256(pre.read_bytes()).hexdigest()
    assert sum(want in ln for ln in steps.splitlines()) >= 1
    assert "この場所で" not in steps


def test_out_folder_given(tmp_path):
    out = tmp_path / "where" / "box"
    _d, paths = _write(tmp_path, out)
    pre = next(p for p in paths if p.name == "preseed.cfg")
    assert pre.parent.parent == out.resolve()
    steps = next(p for p in paths if p.name == "手順.md").read_text("utf-8")
    assert f"--directory {shlex.quote(str(pre.parent))}" in _serve_line(steps)


def test_folder_path_with_space_is_quoted(tmp_path):
    out = tmp_path / "a b" / "box"
    _d, paths = _write(tmp_path, out)
    pre = next(p for p in paths if p.name == "preseed.cfg")
    steps = next(p for p in paths if p.name == "手順.md").read_text("utf-8")
    cmd = _serve_line(steps).split("`")[1]
    args = shlex.split(cmd)
    assert args[args.index("--directory") + 1] == str(pre.parent)


def test_sha_matches_bytes_written(tmp_path):
    _d, paths = _write(tmp_path)
    pre = next(p for p in paths if p.name == "preseed.cfg")
    steps = next(p for p in paths if p.name == "手順.md").read_text("utf-8")
    assert hashlib.sha256(pre.read_bytes()).hexdigest() in steps
    assert b"\r\n" not in pre.read_bytes()
