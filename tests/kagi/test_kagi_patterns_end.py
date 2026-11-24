"""名や道の形は、終わりの改行も通さない（$ は終わりの改行の前でも合うので \\Z で止める）。"""

from kagi import install, machine


def test_machine_patterns_refuse_a_trailing_newline():
    for rx, ok in (
        (machine.NAME, "halo"),
        (machine.USER, "dev"),
        (machine.PATH, "/srv/data"),
        (machine.UNIT, "seed.service"),
        (machine.FP, "SHA256:" + "A" * 43),
    ):
        assert rx.match(ok)
        assert not rx.match(ok + "\n")


def test_install_patterns_refuse_a_trailing_newline():
    for rx, ok in (
        (install._LOCALE, "ja_JP.UTF-8"),
        (install._KEYMAP, "jp"),
        (install._ZONE, "Asia/Tokyo"),
        (install._MIRROR, "deb.debian.org"),
    ):
        assert rx.match(ok)
        assert not rx.match(ok + "\n")
