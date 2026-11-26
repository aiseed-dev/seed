"""検-025 の残り: 設定の一番上（深さ 0）の命令の行の値が、Caddy の写しに出ない事。

一番上の import の行と、中括弧の無い短い書き方（入口が一つで、命令が一番上に並ぶ形）。
今読めている入口・門・送り先は、今まで通り読める。awk は mawk で試す。
"""

import shutil
import subprocess

import pytest

from kagi import machine

FAKE = "notarealvalueZq81Zq81Zq81"

pytestmark = pytest.mark.skipif(shutil.which("awk") is None, reason="awk が無い")


def _awk(text: str, tmp_path) -> str:
    conf = tmp_path / "Caddyfile"
    conf.write_text(text)
    start = machine.SCRIPT.index("  awk '", machine.SCRIPT.index("sec caddy"))
    end = machine.SCRIPT.index("' /etc/caddy/Caddyfile", start)
    prog = machine.SCRIPT[start + len("  awk '") : end]
    awk = shutil.which("mawk") or "awk"
    return subprocess.run([awk, prog, str(conf)], check=True, capture_output=True, text=True).stdout


def test_top_import_args_never_in_snapshot(tmp_path):
    text = (
        "(auth) {\nbasic_auth {\n{args[0]} {args[1]}\n}\n}\n"
        f"import auth admin {FAKE}\n"
        "admin.example.org {\nreverse_proxy 127.0.0.1:9000\n}\n"
    )
    out = _awk(text, tmp_path)
    assert FAKE not in out, out
    assert "  import auth" in out.splitlines(), out
    sites, _ = machine.parse_caddy(out.splitlines())
    assert [s.name for s in sites] == ["admin.example.org"], out
    assert sites[0].upstreams == ["127.0.0.1:9000"]


def test_braceless_top_directives_values_never_in_snapshot(tmp_path):
    text = (
        "app.example.org\n"
        f"header X-Token {FAKE}\n"
        f"import auth admin {FAKE}\n"
        f"request_header X-Key {FAKE}\n"
        "basic_auth {\n"
        f"admin {FAKE}\n"
        "}\n"
        "reverse_proxy 127.0.0.1:8000\n"
    )
    out = _awk(text, tmp_path)
    assert FAKE not in out, out
    sites, _ = machine.parse_caddy(out.splitlines())
    assert [s.name for s in sites] == ["app.example.org"], out
    assert sites[0].upstreams == ["127.0.0.1:8000"]
    assert sites[0].gate == ["basic_auth"]


def test_sites_still_read(tmp_path):
    text = (
        "{\nadmin off\n}\n"
        "(common) {\nheader X-Frame-Options DENY\n}\n"
        "a.example.org,\nb.example.org {\nimport common\nreverse_proxy localhost:8080\n}\n"
        "c.example.org:8443 {\n@lan remote_ip 192.168.0.0/16\nfile_server\n}\n"
    )
    out = _awk(text, tmp_path)
    sites, _ = machine.parse_caddy(out.splitlines())
    names = [s.name for s in sites]
    assert "b.example.org" in names and "c.example.org:8443" in names, out
    b = next(s for s in sites if s.name == "b.example.org")
    assert b.upstreams == ["localhost:8080"]
    c = next(s for s in sites if s.name == "c.example.org:8443")
    assert c.static and c.lan
