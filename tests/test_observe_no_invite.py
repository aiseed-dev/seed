"""claude も招待コードも無い時、seed observe は写真と座標をサーバーへ送らない（検-041）。"""

from typing import ClassVar

import pytest

from seed import cli, local
from seed import client as seed_client
from seed.client import Reading
from seed.records import Line


class FakeClient:
    sent: ClassVar[list] = []

    def __init__(self, server, token, language, **kw):
        self.server = server

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, photos, center=None, *a, **kw):
        FakeClient.sent.append((self.server, len(photos), center))
        return Reading(lines=[Line("overall", "草が大半", 0.8)], data=[], model="m", usage={})


@pytest.fixture
def fake(monkeypatch):
    FakeClient.sent = []
    monkeypatch.setattr(seed_client, "Client", FakeClient)
    monkeypatch.setattr(local, "available", lambda: None)  # この PC に claude が無い
    return FakeClient.sent


def test_no_invite_never_sends(seedfolder, photo, fake, capsys):
    f = str(seedfolder)
    assert cli.main(["observe", "--folder", f, str(photo)]) == 2
    assert fake == []
    err = capsys.readouterr().err
    assert "claude" in err and "招待コード" in err
    # 観察のファイルは今まで通り書く
    assert (seedfolder / "observations" / "2026-11-05-142107.md").exists()


def test_no_invite_explicit_server_never_sends(seedfolder, photo, fake, capsys):
    assert cli.main(["observe", "--folder", str(seedfolder), "--server", str(photo)]) == 2
    assert fake == []
    assert "招待コード" in capsys.readouterr().err


def test_with_invite_says_where_and_what_before_sending(seedfolder, photo, fake, capsys):
    f = str(seedfolder)
    assert (
        cli.main(["invite", "--folder", f, "--server-url", "https://example.test", "CODE-FOR-TEST"]) == 0
    )  # 組（検-093）
    capsys.readouterr()
    assert cli.main(["observe", "--folder", f, "--server-url", "https://example.test", str(photo)]) == 0
    assert len(fake) == 1 and fake[0][0] == "https://example.test"
    out = capsys.readouterr().out
    line = next(x for x in out.splitlines() if "example.test" in x)
    assert "1" in line and "縮めた" in line and "座標" in line


def test_the_line_names_what_else_goes_with_the_photos(seedfolder, photo, fake, capsys, tmp_path):
    """前の観察と、この土地の資料（place.md の Data）と本人の行も一緒に送る時は、その名も一行に出す。"""
    from test_photos import make_jpeg

    f = str(seedfolder)
    assert (
        cli.main(["invite", "--folder", f, "--server-url", "https://example.test", "CODE-FOR-TEST"]) == 0
    )  # 組（検-093）
    url = ["--server-url", "https://example.test"]
    assert cli.main(["observe", "--folder", f, *url, str(photo)]) == 0
    capsys.readouterr()
    place = seedfolder / "place.md"
    text = place.read_text(encoding="utf-8").replace(
        "## Data\n(none)", "## Data\n- geology: 砂岩（出典: 産総研）"
    )
    place.write_text(text, encoding="utf-8")
    later = make_jpeg(tmp_path / "in2" / "2.jpg", lat=34.0513, taken="2026:11:12 09:00:00")
    assert cli.main(["observe", "--folder", f, *url, str(later), "--say", "did: 刈った"]) == 0
    line = next(x for x in capsys.readouterr().out.splitlines() if "example.test" in x)
    assert "座標" in line and "この土地の資料" in line and "前の観察" in line and "本人の行" in line


def test_the_line_leaves_out_what_is_not_sent(seedfolder, photo, fake, capsys):
    f = str(seedfolder)
    assert (
        cli.main(["invite", "--folder", f, "--server-url", "https://example.test", "CODE-FOR-TEST"]) == 0
    )  # 組（検-093）
    capsys.readouterr()
    assert cli.main(["observe", "--folder", f, "--server-url", "https://example.test", str(photo)]) == 0
    line = next(x for x in capsys.readouterr().out.splitlines() if "example.test" in x)
    assert "前の観察" not in line and "この土地の資料" not in line and "本人の行" not in line
