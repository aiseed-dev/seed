# SPDX-License-Identifier: AGPL-3.0-or-later
"""命令、照会、PC の Claude Code の呼び方（検-067 の 1、2。検-050 の残り。検-068 の引数。検-065 の家のサーバー）。

外には問い合わせない（照会の元は差し替える）。claude は走らせない（引数を見る）。uvicorn は立てない。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from test_lookup_fallback import SRC, boom, load, outside_japan, world_sources
from test_photos import make_jpeg

from seed import cli, local, photos
from seed import lookup as L
from seed import records as R
from seed.records import Folder

# ---------------------------------------------------------------- 検-067 の 1 写真の多い観察


def test_observe_refuses_before_copying_when_the_front_would_not_fit(
    seedfolder, tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(R, "FRONT_MAX", 2048)  # 小さくして、少ない写真で同じ形を作る
    f = str(seedfolder)
    assert cli.main(["init", "--folder", f]) == 0
    capsys.readouterr()
    shots = [
        make_jpeg(tmp_path / "in" / f"{i:03d}.jpg", taken=f"2026:11:05 14:{i // 60:02d}:{i % 60:02d}")
        for i in range(120)
    ]
    fit = cli.photos_that_fit("ja")
    assert 0 < fit < len(shots)
    assert cli.main(["observe", "--folder", f, "--claude-code", *map(str, shots)]) == 1
    err = capsys.readouterr().err
    assert str(fit) in err or "observe_too_many_photos" in err
    assert not list((seedfolder / "photos").rglob("*.jpg"))  # 何も写していない
    assert not list((seedfolder / "observations").glob("*.md"))
    # 言った枚数なら、書ける
    assert cli.main(["observe", "--folder", f, "--claude-code", *map(str, shots[:fit])]) == 0
    assert len(list((seedfolder / "observations").glob("*.md"))) == 1


def test_observe_with_few_photos_is_unchanged(seedfolder, photo):
    assert cli.main(["observe", "--folder", str(seedfolder), "--claude-code", str(photo)]) == 0


# ---------------------------------------------------------------- 検-067 の 2 届かなかった元の引き直しの間


class Clock:
    def __init__(self):
        self.t = 1000.0

    def monotonic(self):
        return self.t


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(L, "time", c)
    L.clear_cache()
    yield c
    L.clear_cache()


def test_not_reached_source_waits_before_asking_again(monkeypatch, clock):
    asked = []

    def elevation(s):
        asked.append("elevation_jp")
        return [f"- `data` Elevation 12 m (DEM: 5a). {SRC}"], {}

    def hazard(s):
        asked.append("hazard_jp")
        raise RuntimeError("down")

    monkeypatch.setattr(L, "_load", load({"elevation_jp": elevation, "hazard_jp": hazard}))
    L.data_lines(34.05, 134.25)
    assert sorted(asked) == ["elevation_jp", "hazard_jp"]
    asked.clear()
    clock.t += L.RETRY_SECONDS - 1
    lines = L.data_lines(34.05, 134.25)  # 間の内は引き直さず、覚えた答え（「届かなかった」の行）を返す
    assert asked == [] and "Not reached" in lines[1].text
    clock.t += 1
    L.data_lines(34.05, 134.25)
    assert asked == ["hazard_jp"]
    asked.clear()
    clock.t += 60
    L.data_lines(34.05, 134.25)  # 引き直した時から、また間を置く
    assert asked == []


def test_retry_interval_is_a_module_constant():
    assert L.RETRY_SECONDS == 10 * 60


# ---------------------------------------------------------------- 検-050 の残り 住所の元を芯に


def test_parcel_says_none_but_address_unreached_adds_no_world(monkeypatch, clock):
    """筆の元だけが「無い」と答え、住所ほか日本の元が届かない時は、日本の外とは決めない。"""
    asked = []
    jp = outside_japan()
    for name in ("address_jp", "elevation_jp", "landform_jp", "geology_jp", "soil_jp"):
        jp[name] = boom
    monkeypatch.setattr(L, "_load", load({**jp, **world_sources(asked)}))
    lines = L.data_lines(35.681, 139.767)
    assert asked == []
    assert not any("Open-Meteo" in x.text or "Macrostrat" in x.text or "SoilGrids" in x.text for x in lines)


def test_address_says_none_and_others_unreached_adds_world(monkeypatch, clock):
    asked = []
    jp = outside_japan()
    for name in ("parcel_jp", "elevation_jp", "soil_jp"):
        jp[name] = boom
    monkeypatch.setattr(L, "_load", load({**jp, **world_sources(asked)}))
    L.data_lines(37.5665, 126.978)
    assert sorted(asked) == ["elevation", "geology", "soil"]


def test_address_says_none_but_elevation_shows_japan_adds_no_world(monkeypatch, clock):
    asked = []
    jp = outside_japan()
    jp["elevation_jp"] = lambda s: ([f"- `data` Elevation 12 m (DEM: 5a). {SRC}"], {})
    monkeypatch.setattr(L, "_load", load({**jp, **world_sources(asked)}))
    L.data_lines(34.05, 134.25)
    assert asked == []


# ---------------------------------------------------------------- 検-068 写真の読みの引数


@pytest.fixture
def observed(tmp_path):
    root = tmp_path / "rec"
    folder = Folder(root)
    shot = make_jpeg(tmp_path / "in" / "a.jpg")
    rel = photos.import_photos(folder, [shot])
    obs = photos.observation_for(folder, rel, "ja")
    return folder, obs


class Stop(Exception):
    pass


def _capture(monkeypatch):
    seen = {}

    def run(cmd, cwd, timeout, env=None):
        seen["cmd"], seen["cwd"] = list(cmd), Path(cwd)
        seen["text"] = getattr(cmd, "text", "")
        seen["system"] = getattr(cmd, "system", None)
        raise Stop

    monkeypatch.setattr(local, "available", lambda: "/usr/bin/claude")
    monkeypatch.setattr(local, "_run", run)
    return seen


def _dirs(cmd: list[str], cwd: Path) -> list[str]:
    out = [os.path.abspath(cwd)]
    for i, a in enumerate(cmd):
        if a == "--add-dir":
            out.append(cmd[i + 1])
    return out


def _under(path: str, dirs: list[str]) -> bool:
    return any(os.path.commonpath([d, path]) == d for d in dirs)


def _photo_paths(text: str) -> list[str]:
    return [line[2:].split("  (")[0] for line in text.splitlines() if line.startswith("- /")]


def test_read_is_restricted_and_photos_are_in_reach(observed, monkeypatch):
    folder, obs = observed
    seen = _capture(monkeypatch)
    with pytest.raises(Stop):
        local.read(folder, obs)
    cmd = seen["cmd"]
    assert "--restricted" in cmd
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
    assert cmd[cmd.index("--tools") + 1] == "Read" and cmd[cmd.index("--allowedTools") + 1] == "Read"
    assert seen["cwd"] == folder.root  # 作業のフォルダーは記録のフォルダー
    paths = _photo_paths(seen["text"])
    assert paths and all(_under(p, _dirs(cmd, seen["cwd"])) for p in paths)
    # 手引きは --system-prompt-file（claude が自分で読む）。依頼の文にも、Read で読ませる道にも入れない
    assert cmd[cmd.index("--system-prompt-file") + 1] == local.SYSTEM_FILE
    assert seen["system"] and seen["system"] not in seen["text"]
    assert "--add-dir" not in cmd  # 普通のフォルダーでは、足す所は無い


def test_symlinked_photos_folder_is_added(tmp_path, monkeypatch):
    root = tmp_path / "rec"
    real = tmp_path / "disk2" / "photos"
    real.mkdir(parents=True)
    root.mkdir()
    (root / "photos").symlink_to(real, target_is_directory=True)
    folder = Folder(root)
    rel = photos.import_photos(folder, [make_jpeg(tmp_path / "in" / "a.jpg")])
    obs = photos.observation_for(folder, rel, "ja")
    seen = _capture(monkeypatch)
    with pytest.raises(Stop):
        local.read(folder, obs)
    cmd = seen["cmd"]
    dirs = _dirs(cmd, seen["cwd"])
    assert os.path.realpath(real) in dirs
    for p in _photo_paths(seen["text"]):
        assert _under(p, dirs) and _under(os.path.realpath(p), dirs)


def test_symlinked_folder_is_added_by_the_name_the_prompt_uses(tmp_path, monkeypatch):
    real = tmp_path / "disk2" / "rec"
    real.mkdir(parents=True)
    root = tmp_path / "rec"
    root.symlink_to(real, target_is_directory=True)
    folder = Folder(root)
    rel = photos.import_photos(folder, [make_jpeg(tmp_path / "in" / "a.jpg")])
    obs = photos.observation_for(folder, rel, "ja")
    seen = _capture(monkeypatch)
    with pytest.raises(Stop):
        local.read(folder, obs)
    dirs = _dirs(seen["cmd"], Path(os.path.realpath(seen["cwd"])))  # 子の作業のフォルダーは、解いた道になる
    for p in _photo_paths(seen["text"]):
        assert _under(p, dirs)


@pytest.mark.parametrize("call", ["plan", "ask", "grow"])
def test_other_reads_are_restricted_too(tmp_path, monkeypatch, call):
    from seed import handbook as HB

    folder = Folder(tmp_path)
    seen = _capture(monkeypatch)
    monkeypatch.setattr(HB, "load", lambda f: type("H", (), {"plan": "計画の章", "keys": R.READING_KEYS})())
    monkeypatch.setattr(local, "system_prompt", lambda f, chapter=None: "手引き")
    with pytest.raises(Stop):
        if call == "plan":
            local.plan(folder, R.Plan(since="2026-11-01", language="ja"))
        elif call == "ask":
            local.ask(folder, "system", "user", {"type": "object"})
        else:
            local.grow(folder, R.Plan(since="2026-11-01", language="ja"))
    cmd = seen["cmd"]
    assert "--restricted" in cmd and cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
    assert seen["cwd"] == folder.root


def test_grow_check_is_restricted(tmp_path, monkeypatch):
    seen = _capture(monkeypatch)
    scene = type("Sc", (), {"when": "2026-11", "title": "t", "see": ["a"], "strips": [], "marks": []})()
    scene.side = type("Si", (), {"mulch_label": "", "roots": []})()
    with pytest.raises(Stop):
        local.grow_check(tmp_path / "grow" / "01.png", scene, tmp_path)
    cmd = seen["cmd"]
    assert "--restricted" in cmd and cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
    assert _under(str(tmp_path / "grow" / "01.png"), _dirs(cmd, seen["cwd"]))


def test_command_keeps_the_old_positional_form():
    cmd = local._command("claude", "text", "system", {"type": "object"}, "opus", "low")
    assert cmd[:2] == ["claude", "-p"] and "--restricted" in cmd and "--add-dir" not in cmd


# ---------------------------------------------------------------- 検-065 家のサーバーの繋ぎの数と時間


def test_home_passes_connection_limits_to_uvicorn(seedfolder, monkeypatch):
    uvicorn = pytest.importorskip("uvicorn")
    from seed.server import main as server_main

    got = {}
    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: got.update(k))
    monkeypatch.setattr(server_main, "create_app", lambda: None)
    args = ["home", "--folder", str(seedfolder), "--host", "127.0.0.1", "--port", "8871", "--no-code"]
    assert cli.main(args) == 0
    assert got["limit_concurrency"] == cli.HOME_LIMIT_CONCURRENCY
    assert got["timeout_keep_alive"] == cli.HOME_KEEP_ALIVE_S
    assert 0 < cli.HOME_LIMIT_CONCURRENCY < 1024 and 0 < cli.HOME_KEEP_ALIVE_S <= 30
