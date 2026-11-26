"""検-026: `KAGI_APP_WEB_PORT` で開く Web の画面は、毎回作る一度きりの合言葉が URL に無いと何も出さない。

合言葉は URL の問いの部分（`?k=…`）で渡す。Flet 1.1 の Web では、繋いだ時の `page.route` に
ブラウザーの道と問いの部分が入り（例 `/?k=abc`）、`page.query` がそれを読む。ここでは
Flet の `QueryString` をそのまま使い、偽の page の route から読ませる。
"""

import asyncio

import pytest

ft = pytest.importorskip("flet")
from flet.controls.query_string import QueryString

from kagi import app

KEY = "test-key-not-a-secret-123"


class FakePage:
    """route と query だけを持つ。合言葉が合わない時は、ほかの物に触らずに返る事を見る。"""

    def __init__(self, route):
        self.route = route
        self.query = QueryString(self)

    def __getattr__(self, name):
        raise AssertionError(f"合言葉の合わない繋ぎで page.{name} に触った")

    def __setattr__(self, name, value):
        if name not in ("route", "query"):
            raise AssertionError(f"合言葉の合わない繋ぎで page.{name} を書いた")
        object.__setattr__(self, name, value)


def test_flet_query_reads_route():
    assert FakePage(f"/?k={KEY}").query.to_dict.get("k") == KEY
    assert FakePage(f"/?x=1&k={KEY}#a").query.to_dict.get("k") == KEY


@pytest.mark.parametrize("route", ["/", "/?k=", "/?k=wrong", f"/?k={KEY}x", f"/?K={KEY}", "", None])
def test_wrong_or_missing_key_shows_nothing(tmp_path, route):
    main = app.make_main(tmp_path, web_key=KEY)
    asyncio.run(main(FakePage(route)))  # 何にも触らずに返る


def test_web_ok():
    assert app.web_ok(FakePage(f"/?k={KEY}"), KEY)
    assert not app.web_ok(FakePage("/?k=wrong"), KEY)
    assert not app.web_ok(FakePage("/"), KEY)


def test_run_web_makes_key_and_prints_url(tmp_path, monkeypatch, capsys):
    seen = {}

    def fake_run(main, **kw):
        seen.update(kw, main=main)

    monkeypatch.setattr(ft, "run", fake_run)
    monkeypatch.setenv(app.WEB_PORT_ENV, "58123")
    made = []
    real = app.make_main

    def spy(d, web_key=None):
        made.append(web_key)
        return real(d, web_key=web_key)

    monkeypatch.setattr(app, "make_main", spy)
    app.run(tmp_path)
    key = made[0]
    assert key and len(key) >= 32
    out = capsys.readouterr().out.strip().splitlines()
    assert out == [f"http://127.0.0.1:58123/?k={key}"]
    assert seen["host"] == "127.0.0.1" and seen["port"] == 58123
    assert seen["view"] == ft.AppView.WEB_BROWSER
    # 毎回違う
    app.run(tmp_path)
    assert made[1] != key


@pytest.mark.parametrize("port", ["", "abc", "５８１２３", "²"])
def test_run_desktop_without_key(tmp_path, monkeypatch, port):
    seen = {}
    monkeypatch.setattr(ft, "run", lambda main, **kw: seen.update(kw))
    monkeypatch.setenv(app.WEB_PORT_ENV, port)
    app.run(tmp_path)
    assert seen == {}
