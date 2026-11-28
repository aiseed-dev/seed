"""預かりでは Claude を呼ばない（設計書 §5.27 の 24）。

seed hold の起こし方（deploy/hold/seed-hold.service）は SEED_CLAUDE を無い道に固定する。その環境では、
seed.local の Claude Code を呼ぶ道（available、読み、計画、ask、絵、絵の確かめ）が必ず誤りになり、
本物の claude を走らせない（subprocess を差し替え、呼ばれない事を見る）。PATH に claude が在っても同じ。
加えて、seed.hold の下のどのファイルも seed.local と seed.voice を import しない事を、ファイルを読んで見る。
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

from seed import local
from seed import records as R

REAL_AVAILABLE = local.available  # conftest が各テストで None を返す物に替えるので、読み込んだ時の物を持つ
ROOT = Path(__file__).resolve().parent.parent
UNIT = ROOT / "deploy" / "hold" / "seed-hold.service"
HOLD = ROOT / "src" / "seed" / "hold"


def unit_claude() -> str:
    """seed hold の systemd の単位が SEED_CLAUDE に入れる値。"""
    m = re.search(r"^Environment=SEED_CLAUDE=(\S+)\s*$", UNIT.read_text("utf-8"), re.MULTILINE)
    assert m, "seed-hold.service に Environment=SEED_CLAUDE= が無い"
    return m.group(1)


@pytest.fixture
def no_claude_env(tmp_path, monkeypatch):
    """seed hold と同じ SEED_CLAUDE。PATH の頭に偽の claude を置き、subprocess の起こしは全部見張る。"""
    value = unit_claude()
    assert Path(value).is_absolute() and not Path(value).exists()
    monkeypatch.setenv("SEED_CLAUDE", value)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "claude"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{Path(sys.executable).parent}:/usr/bin:/bin")
    monkeypatch.setattr(local, "available", REAL_AVAILABLE)
    calls = []

    def boom(*a, **k):
        calls.append(a[0] if a else k.get("args"))
        raise AssertionError("預かりの環境で過程を起こそうとした")

    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr(local.subprocess, "run", boom)
    return calls


def _folder(tmp_path) -> tuple[R.Folder, R.Observation]:
    folder = R.Folder(tmp_path / "rec")
    folder.observations.mkdir(parents=True)
    obs = R.Observation(date="2026-11-28", time="10:00:00", language="ja")
    obs.write(folder.observations / obs.filename)
    return folder, obs


def test_available_is_none_even_with_claude_on_path(no_claude_env):
    import shutil

    assert shutil.which("claude")  # PATH には在る
    assert local.command() == unit_claude()
    assert local.available() is None
    assert no_claude_env == []


def test_local_calls_fail_and_run_nothing(no_claude_env, tmp_path):
    folder, obs = _folder(tmp_path)
    calls = [
        lambda: local.read(folder, obs),
        lambda: local.ask(folder, "system", "user", {"type": "object"}),
        lambda: local.plan(folder, R.Plan(since="2026-11-01")),
        lambda: local.grow(folder, R.Plan(since="2026-11-01")),
        lambda: local.grow_check(tmp_path / "x.png", None, tmp_path),
    ]
    for call in calls:
        with pytest.raises(local.LocalError) as e:
            call()
        assert e.value.word in ("local_missing", "handbook_no_plan")
    with pytest.raises(local.LocalError) as e:
        local.read(folder, obs)
    assert e.value.word == "local_missing"
    assert no_claude_env == []  # claude も、ほかの過程も起こしていない


def _imports(path: Path) -> set[str]:
    """ファイルが import する module の名（seed.hold から見た相対も、seed.<名> に直す）。"""
    tree = ast.parse(path.read_text("utf-8"), filename=str(path))
    pkg = ["seed", "hold"]
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = pkg[: len(pkg) - node.level + 1] if node.level else []
            mod = ".".join([*base, *(node.module.split(".") if node.module else [])])
            out.add(mod)
            out.update(f"{mod}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "import_module":
            out.update(a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str))
    return out


def test_hold_never_imports_local_or_voice():
    files = sorted(HOLD.glob("*.py"))
    assert files
    bad = {"seed.local", "seed.voice"}
    for path in files:
        got = _imports(path)
        hit = {m for m in got if m in bad or any(m.startswith(b + ".") for b in bad)}
        assert not hit, f"{path.name} が {sorted(hit)} を import している"
        text = path.read_text("utf-8")
        assert "seed.local" not in text and "seed.voice" not in text, path.name


def test_imports_reader_sees_relative_forms(tmp_path):
    """読み方の確かめ: 相対の書き方でも seed.local に直して見つける。"""
    hold = tmp_path / "seed" / "hold"
    hold.mkdir(parents=True)
    for src in ("from .. import local\n", "from ..local import read\n", "import seed.voice\n"):
        p = hold / "x.py"
        p.write_text(src)
        got = _imports(p)
        assert got & {"seed.local", "seed.voice"} or any(m.startswith("seed.local.") for m in got), src


def test_importing_hold_pulls_in_no_local_or_voice():
    """seed.hold の下の module を全部読み込んでも、seed.local と seed.voice は読み込まれない（別の過程で見る）。"""
    code = (
        "import importlib, pkgutil, sys, seed.hold\n"
        "for m in pkgutil.iter_modules(seed.hold.__path__):\n"
        "    importlib.import_module('seed.hold.' + m.name)\n"
        "print(sorted(k for k in ('seed.local', 'seed.voice') if k in sys.modules))\n"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False)
    assert r.returncode == 0, r.stderr[-2000:]
    assert r.stdout.strip().splitlines()[-1] == "[]"
