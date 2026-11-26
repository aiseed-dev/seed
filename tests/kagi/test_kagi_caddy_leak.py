"""柚木さんのレポート 5 章の終わり: Caddy の写しに、認証の値が出ない事。

字下げ無し、空白の字下げ、basic_auth の利用者の名が admin・root・import の時。
"""

import shutil
import subprocess

import pytest

from kagi import machine

FAKE = "not-a-real-hash-Zq81Zq81Zq81Zq81"
BCRYPT = "$2a$14$notarealhashnotarealhashnotarealhashnotarealhash0"


def _awk(text: str, tmp_path) -> str:
    conf = tmp_path / "Caddyfile"
    conf.write_text(text)
    start = machine.SCRIPT.index("  awk '", machine.SCRIPT.index("sec caddy"))
    end = machine.SCRIPT.index("' /etc/caddy/Caddyfile", start)
    prog = machine.SCRIPT[start + len("  awk '") : end]
    return subprocess.run(["awk", prog, str(conf)], check=True, capture_output=True, text=True).stdout


def _conf(indent: str, user: str) -> str:
    i, ii = indent, indent * 2
    return (
        "{\n" + i + "admin off\n}\n"
        "admin.example.org {\n"
        f"{i}basic_auth {{\n{ii}{user} {BCRYPT}\n{ii}{user} {FAKE}\n{i}}}\n"
        f'{i}@ok header Authorization "Bearer {FAKE}"\n'
        f"{i}reverse_proxy 127.0.0.1:9000 {{\n{ii}header_up X-Token {FAKE}\n{i}}}\n"
        f'{i}respond "nope" 401\n}}\n'
    )


@pytest.mark.skipif(shutil.which("awk") is None, reason="awk が無い")
@pytest.mark.parametrize("indent", ["", "  ", "    ", "\t"])
@pytest.mark.parametrize("user", ["admin", "root", "import", "kakari"])
def test_caddy_values_never_in_snapshot(tmp_path, indent, user):
    out = _awk(_conf(indent, user), tmp_path)
    assert FAKE not in out and "$2a$" not in out and "Bearer" not in out and "nope" not in out, out
    sites, _ = machine.parse_caddy(out.splitlines())
    assert [s.name for s in sites] == ["admin.example.org"], out
    assert sites[0].gate == ["basic_auth", "Authorization の照合"]
    assert sites[0].upstreams == ["127.0.0.1:9000"]


@pytest.mark.skipif(shutil.which("awk") is None, reason="awk が無い")
def test_several_sites_and_snippet_without_indent(tmp_path):
    text = (
        "(common) {\nheader X-Frame-Options DENY\n}\n"
        "a.example.org, b.example.org {\nimport common\nroot * /srv/www\nfile_server\n}\n"
        f"c.example.org {{\nbasic_auth {{\nroot {BCRYPT}\n}}\nreverse_proxy localhost:8080\n}}\n"
    )
    out = _awk(text, tmp_path)
    assert "$2a$" not in out, out
    sites, _ = machine.parse_caddy(out.splitlines())
    assert [s.name for s in sites] == ["a.example.org", "b.example.org", "c.example.org"]
    assert sites[0].static and sites[2].gate == ["basic_auth"] and sites[2].upstreams == ["localhost:8080"]
    assert "  import common" in out.splitlines() and "  root /srv/www" in out.splitlines()


# ---- 検-045: 名が形に合わない入口も、区切りを出す（門と送り先を前の入口に付けない）----


def _sites(text, tmp_path):
    out = _awk(text, tmp_path)
    assert "$2a$" not in out and "Bearer" not in out and FAKE not in out, out
    sites, _ = machine.parse_caddy(out.splitlines())
    return [(s.name, s.upstreams, s.gate) for s in sites], out


def _gated(name, up):
    return f"{name} {{\n\tbasic_auth {{\n\t\tadmin {BCRYPT}\n\t}}\n\treverse_proxy {up}\n}}\n"


def _open(name, up):
    return f"{name} {{\n\treverse_proxy {up}\n}}\n"


@pytest.mark.skipif(shutil.which("awk") is None, reason="awk が無い")
@pytest.mark.parametrize("odd", ["{$ADMIN_HOST}", "例え.jp"])
def test_odd_name_after_open_site(tmp_path, odd):
    got, out = _sites(_open("b.example.com", "127.0.0.1:1") + _gated(odd, "127.0.0.1:2"), tmp_path)
    assert got == [
        ("b.example.com", ["127.0.0.1:1"], []),
        (machine.UNREAD_SITE, ["127.0.0.1:2"], ["basic_auth"]),
    ]
    assert odd not in out


@pytest.mark.skipif(shutil.which("awk") is None, reason="awk が無い")
def test_two_odd_names_in_a_row_and_odd_first(tmp_path):
    text = (
        _gated("{$A}", "127.0.0.1:1")
        + _open("例え.jp", "127.0.0.1:2")
        + _open("c.example.com", "127.0.0.1:3")
    )
    got, _ = _sites(text, tmp_path)
    assert got == [
        (machine.UNREAD_SITE, ["127.0.0.1:1"], ["basic_auth"]),
        (machine.UNREAD_SITE, ["127.0.0.1:2"], []),
        ("c.example.com", ["127.0.0.1:3"], []),
    ]


@pytest.mark.skipif(shutil.which("awk") is None, reason="awk が無い")
def test_several_names_and_matcher_like_word(tmp_path):
    text = (
        _open("z.example.com", "127.0.0.1:9")
        + _gated("a.example.com, b.example.com", "127.0.0.1:1")
        + _gated("d.example.com @x", "127.0.0.1:2")
        + _open("e.example.com", "127.0.0.1:3")
    )
    got, _ = _sites(text, tmp_path)
    assert got == [
        ("z.example.com", ["127.0.0.1:9"], []),
        ("a.example.com", ["127.0.0.1:1"], ["basic_auth"]),
        ("b.example.com", ["127.0.0.1:1"], ["basic_auth"]),
        ("d.example.com", ["127.0.0.1:2"], ["basic_auth"]),
        ("e.example.com", ["127.0.0.1:3"], []),
    ]


@pytest.mark.skipif(shutil.which("awk") is None, reason="awk が無い")
def test_odd_snippet_and_global_options_are_not_sites(tmp_path):
    text = "{\n\tadmin off\n}\n(日本) {\n\treverse_proxy 127.0.0.1:7\n}\n" + _open(
        "a.example.com", "127.0.0.1:1"
    )
    got, _ = _sites(text, tmp_path)
    assert got == [("a.example.com", ["127.0.0.1:1"], [])]


def test_unread_site_in_check_and_never_matches_door(tmp_path):
    from test_kagi_machine import KEY_A, NOW, PORTS, facts_text, table_text

    pub = tmp_path / "a.pub"
    pub.write_text(KEY_A + "\n")
    extra = ""
    tbl = machine.parse_table(
        table_text(str(pub), extra=extra)
        + '\n[[door]]\nhost = "box"\nsite = "?"\nauth = "gate"\n'
        + '\n[[door]]\nhost = "box"\nsite = "b.example.com"\nauth = "gate"\n'
    )
    caddy = (
        "site b.example.com\n  reverse_proxy 127.0.0.1:1\nsite ?\n  basic_auth\n  reverse_proxy 127.0.0.1:2"
    )
    f = machine.check(tbl, "box", machine.parse_facts(facts_text(caddy=caddy)), PORTS, {"k-a"}, NOW)
    doors = [(x.fix, x.result) for x in f if x.what == "入口"]
    assert any(fix and r.startswith("門が無い: b.example.com") for fix, r in doors), doors
    assert any(fix and "名が読めない入口" in r for fix, r in doors), doors
    # 表の site = "?" は、名の読めない入口と合わせない
    assert any(fix and "表にあって、Caddy の設定に無い: ?" in r for fix, r in doors), doors
    # 入口の表が無い機械でも落ちない
    tbl.doors = []
    f = machine.check(tbl, "box", machine.parse_facts(facts_text(caddy=caddy)), PORTS, {"k-a"}, NOW)
    assert any("名が読めない入口" in x.result for x in f if x.what == "入口")


# ---- 検-025 の残り: import の行は snippet の名だけ ----


@pytest.mark.skipif(shutil.which("awk") is None, reason="awk が無い")
def test_import_args_never_in_snapshot(tmp_path):
    arg = "QWxhZGRpbjpvcGVuc2VzYW1lQWxhZGRpbjpvcGVu"
    text = f"a.example.com {{\n\timport auth admin {arg}\n\timport common\n\treverse_proxy 127.0.0.1:1\n}}\n"
    out = _awk(text, tmp_path)
    assert arg not in out and "admin" not in out.replace("a.example.com", ""), out
    assert "  import auth" in out.splitlines() and "  import common" in out.splitlines()
