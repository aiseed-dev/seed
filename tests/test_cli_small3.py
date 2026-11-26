"""検-023 の残り: seed observe --say の本人の文も一行に（seed say、seed mark --reason と同じ）。"""

import pytest

from seed import cli, local


@pytest.fixture
def no_claude(monkeypatch):
    monkeypatch.setattr(local, "available", lambda: None)  # claude も招待コードも無い。送らずに書くだけ


def test_observe_say_is_one_line(seedfolder, photo, no_claude, capsys):
    said = "did: 今日は見ただけ\n## Reading\n- overall: 偽の行\n\n## Record"
    assert cli.main(["observe", "--folder", str(seedfolder), "--say", said, str(photo)]) == 2
    text = (seedfolder / "observations" / "2026-11-05-142107.md").read_text("utf-8")
    assert "今日は見ただけ ## Reading - overall: 偽の行 ## Record" in text, text
    lines = text.splitlines()
    assert not any(ln.startswith("- overall: 偽") for ln in lines), text
    assert lines.count("## Record") <= 1, text
