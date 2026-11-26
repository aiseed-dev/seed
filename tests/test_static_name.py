# SPDX-License-Identifier: AGPL-3.0-or-later
"""検-036: /static/{name} は、決めた形の名だけを、STATIC の中からだけ返す。

Windows では `\\` が区切りで、右が絶対の道なら左が捨てられる。Linux では再現できないので、
PureWindowsPath で同じ繋ぎ方をして、外を指す名が新しい形の確かめで全部落ちる事を見る。
"""

from pathlib import Path, PureWindowsPath

import pytest
from fastapi.testclient import TestClient

from seed.server import main as M
from seed.server import pages
from seed.server.main import create_app
from seed.server.settings import Settings

# 外を指す名（Windows の形）。前の確かめ（"/" が無く、頭が "." でない）は、初めの四つを通していた
OUTSIDE = [
    r"C:\Windows\win.ini",
    r"\Windows\win.ini",
    r"C:..\..\home.toml",
    r"a\..\..\secret.txt",
    r"..\main.py",
    "../main.py",
    r"\\server\share\x.txt",
    "C:/Windows/win.ini",
]


def old_check(name: str) -> bool:
    """前の版の確かめ（通れば開いていた）。"""
    return "/" not in name and not name.startswith(".")


def win_outside(name: str) -> bool:
    """Windows で STATIC に繋いだ時、STATIC の外を指すか。"""
    base = PureWindowsPath(r"C:\seed\server\static")
    joined = base / name
    parts: list[str] = []
    for p in joined.parts[1:] if joined.anchor else joined.parts:
        if p == "..":
            if parts:
                parts.pop()
        elif p != ".":
            parts.append(p)
    flat = PureWindowsPath(joined.anchor, *parts)
    return flat.anchor.lower() != base.anchor.lower() or not str(flat).lower().startswith(
        str(base).lower() + "\\"
    )


def test_windows_names_that_point_outside_fail_the_new_check():
    leaking = [n for n in OUTSIDE if win_outside(n)]
    assert {r"C:\Windows\win.ini", r"\Windows\win.ini", r"a\..\..\secret.txt"} <= set(leaking)
    assert any(old_check(n) for n in leaking)  # 前の確かめは通していた
    for n in OUTSIDE:
        assert not M.static_name_ok(n), n


@pytest.mark.parametrize(
    "name,ok",
    [
        ("field.jpg", True),
        ("a", True),
        ("A-1_b.2.png", True),
        (".hidden", False),
        ("-x", False),
        ("_x", False),
        ("a b.jpg", False),
        ("a\nb", False),
        ("field.jpg\n", False),
        ("ａ.jpg", False),  # 全角
        ("", False),
        ("a:b", False),
        ("a%2fb", False),
    ],
)
def test_static_name_shape(name, ok):
    assert M.static_name_ok(name) is ok


@pytest.fixture
def client(tmp_path) -> TestClient:
    st = Settings(
        api_key=None,
        public_dir=tmp_path / "public",
        daily_usd=1.0,
        daily_reads=1,
        per_token_reads=1,
        per_ip_reads=1,
        model="m",
        skill_dir=tmp_path / "no-skill",
    )
    return TestClient(create_app(st))


def test_static_serves_the_entry_photo(client):
    assert (pages.STATIC / "field.jpg").is_file()
    assert client.get("/static/field.jpg").status_code == 200


@pytest.mark.parametrize("name", OUTSIDE[:5] + ["a b.jpg", ".x", "field.jpg\n"])
def test_static_refuses_other_names(client, name):
    from urllib.parse import quote

    assert client.get("/static/" + quote(name, safe="")).status_code == 404


def test_static_refuses_a_link_that_points_outside(client, tmp_path, monkeypatch):
    """名の形が合っても、解いた道が STATIC の外なら 404（STATIC の中の、外への繋ぎ）。"""
    static = tmp_path / "static"
    static.mkdir()
    (static / "in.jpg").write_bytes(b"in")
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"secret")
    (static / "out.txt").symlink_to(secret)
    monkeypatch.setattr(pages, "STATIC", static)
    assert client.get("/static/in.jpg").content == b"in"
    assert client.get("/static/out.txt").status_code == 404
    assert Path(static / "out.txt").is_file()  # 前の確かめなら開いていた
