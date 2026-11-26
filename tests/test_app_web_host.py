"""seed app --web が待つ番地（検-037）。ft.run を差し替えて、渡した引数を見る。"""

import flet as ft
import pytest

from seed import cli
from seed.app import main as app_main


@pytest.fixture
def ran(monkeypatch):
    calls = []
    monkeypatch.setattr(app_main.ft, "run", lambda *a, **k: calls.append(k))
    return calls


def test_web_waits_on_loopback_by_default(ran, tmp_path, capsys):
    assert cli.main(["--folder", str(tmp_path), "app", "--web", "--port", "8999"]) == 0
    assert ran[0]["host"] == "127.0.0.1"
    assert ran[0]["view"] == ft.AppView.WEB_BROWSER
    assert ran[0]["port"] == 8999
    assert capsys.readouterr().err == ""


def test_run_default_host_is_loopback(ran):
    app_main.run(web=True)
    assert ran[0]["host"] == "127.0.0.1"


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_loopback_hosts_are_quiet(ran, tmp_path, capsys, host):
    assert cli.main(["--folder", str(tmp_path), "app", "--web", "--host", host]) == 0
    assert ran[0]["host"] == host
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.5"])
def test_open_host_warns_one_line(ran, tmp_path, capsys, host):
    assert cli.main(["--folder", str(tmp_path), "app", "--web", "--host", host]) == 0
    assert ran[0]["host"] == host
    err = capsys.readouterr().err.strip()
    assert host in err and len(err.splitlines()) == 1


def test_window_app_passes_no_web_host(ran, tmp_path):
    """窓の PC 版は Flet が中で繋ぐ。host は 127.0.0.1 のまま（網に開かない）。"""
    assert cli.main(["--folder", str(tmp_path), "app"]) == 0
    assert ran[0]["view"] == ft.AppView.FLET_APP
    assert ran[0]["host"] == "127.0.0.1"
