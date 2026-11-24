# SPDX-License-Identifier: AGPL-3.0-or-later
"""MCP の窓: 観察の名は畑の外へ出ない。待ち受けの既定は loopback。"""

import asyncio
import inspect

import pytest

pytest.importorskip("mcp")

from seed import cli, mcp_server


def make_project(tmp_path):
    from seed import settings as settings_mod

    project = tmp_path / "proj"
    project.mkdir()
    settings_mod.load(project, create=True)
    st = settings_mod.load(project, create=False)
    obs = st.records.observations
    obs.mkdir(parents=True, exist_ok=True)
    (obs / "2026-10-28-121701.md").write_text("# ok\n", encoding="utf-8")
    (tmp_path / "secret.md").write_text("SECRET", encoding="utf-8")
    (project / "secret.md").write_text("SECRET", encoding="utf-8")
    return project


def call(server, name, **args):
    out = asyncio.run(server.call_tool(name, args))
    return out


def read_tool(server):
    return server._tool_manager.get_tool("read").fn if hasattr(server, "_tool_manager") else None


def try_read(server, observation):
    try:
        res = call(server, "read", observation=observation)
    except Exception as e:  # noqa: BLE001
        return "ERR " + str(e)
    return str(res)


@pytest.mark.parametrize(
    "name",
    ["../../secret", "../secret.md", "/etc/passwd", "../proj/secret", "..", ".", "a/b", "x\n", ""],
)
def test_read_rejects_escaping_names(tmp_path, name):
    server = mcp_server.build(make_project(tmp_path))
    text = try_read(server, name)
    assert "SECRET" not in text


def test_read_normal_name(tmp_path):
    server = mcp_server.build(make_project(tmp_path))
    assert "# ok" in try_read(server, "2026-10-28-121701")
    assert "# ok" in try_read(server, "2026-10-28-121701.md")


def test_run_default_host_is_loopback():
    assert inspect.signature(mcp_server.run).parameters["host"].default == "127.0.0.1"
    assert mcp_server.is_loopback("127.0.0.1") and mcp_server.is_loopback("::1")
    assert mcp_server.is_loopback("localhost")
    assert not mcp_server.is_loopback("0.0.0.0") and not mcp_server.is_loopback("192.168.1.5")


def test_cli_mcp_default_host_and_warning(tmp_path, monkeypatch, capsys):
    args = cli.parser().parse_args(["mcp", "--http"])
    assert args.host == "127.0.0.1"
    seen = {}
    monkeypatch.setattr(mcp_server, "run", lambda *a, **k: seen.update(k))
    monkeypatch.setattr(cli, "_field_project", lambda a: tmp_path)
    assert cli.cmd_mcp(None, args) == 0
    assert seen["host"] == "127.0.0.1" and capsys.readouterr().err == ""
    args = cli.parser().parse_args(["mcp", "--http", "--host", "0.0.0.0"])
    assert cli.cmd_mcp(None, args) == 0
    assert "0.0.0.0" in capsys.readouterr().err
