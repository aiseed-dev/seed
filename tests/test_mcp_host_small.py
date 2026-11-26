"""検-003 の残り: 外に開く時の一行を出さないのは、MCP の部品が守りを入れる三つの番地の時だけ。

部品（mcp の lowlevel／mcpserver）が、外の頁からの要求を断る守りを入れるのは、
host が 127.0.0.1、localhost、::1 の時だけ。127.0.0.2 などは守りが入らないので、一行を出す。
"""

import pytest

pytest.importorskip("mcp")

from seed import cli, mcp_server


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_guarded_hosts_are_loopback(host):
    assert mcp_server.is_loopback(host)


@pytest.mark.parametrize("host", ["127.0.0.2", "127.1.2.3", "0:0:0:0:0:0:0:1", "LOCALHOST", "0.0.0.0"])
def test_other_hosts_are_not(host):
    assert not mcp_server.is_loopback(host)


def test_cli_mcp_warns_for_127_0_0_2(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mcp_server, "run", lambda *a, **k: None)
    monkeypatch.setattr(cli, "_field_project", lambda a: tmp_path)
    args = cli.parser().parse_args(["mcp", "--http", "--host", "127.0.0.2"])
    assert cli.cmd_mcp(None, args) == 0
    err = capsys.readouterr().err.strip()
    assert "127.0.0.2" in err and len(err.splitlines()) == 1
