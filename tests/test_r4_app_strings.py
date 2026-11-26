"""seed observe の、写真が多すぎて一つの観察に入らない時の文（cli.cmd_observe が引数 n と max で使う）。"""

from seed.app.strings import STRINGS, s


def test_observe_too_many_photos_both_languages():
    for lang in ("ja", "en"):
        assert "observe_too_many_photos" in STRINGS[lang]
        got = s("observe_too_many_photos", lang, n=250, max=200)
        assert "250" in got and "200" in got and "{" not in got
