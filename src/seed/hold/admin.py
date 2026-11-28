# SPDX-License-Identifier: AGPL-3.0-or-later
"""預かりの管理の命令（設計書 §5.27 の 11、12）。機械の上で、預かりの利用者として打つ。

    python -m seed.hold.admin enrol <呼び名>     登録用のコードを一度だけ端末に出す（ほかには書かない）
    python -m seed.hold.admin list               人の id、呼び名、状態、使っている量
    python -m seed.hold.admin usage <id>
    python -m seed.hold.admin suspend <id>       止める（止めている間は何も出来ない）
    python -m seed.hold.admin unsuspend <id>
    python -m seed.hold.admin delete <id> [--yes]

- 置き場などは HoldSettings.from_env（SEED_HOLD_ROOT ほか）。
- 管理は人の記録を開く範囲を持たない（12）。命令は記録の中身を読まない・出さない（量はファイルの大きさの合計だけ）。
- token、登録用のコード、パスキーの値は出さない（enrol のコードを、出した時に一度だけ出すのを除く）。
- 操作ごとに記録（SEED_AUDIT）へ一行。人の id と命令の名だけ。コードの値は書かない。
- 消す時、サービスを止めなくてよい。消す順は閉じた印が先で、サービスの受け口は人のフォルダーに置く直前と
  置いた後に人の台帳をファイルから読み直す。閉じていれば、置いた物と一時の物を消して断る。受け口は人の根を
  作らない（根の中の下のフォルダーだけを作る）ので、消した後に届いた受けで people/<id>/ がまた出来る事も無い。
- delete は、登録用のコードの台帳の行と、途中の動画も消す。Claude の客の台帳（B の clients.json）は
  サービスの過程の中の物なので、ここからは外さない（サービスの掃除か、起き直した時に外れる）。
- 量（list、usage）は、止めた人も、ファイルの大きさの合計だけを見る。root では打たない。
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable

from .app import forget_elsewhere
from .context import HoldContext
from .enrol import issue_enrol_code
from .people import NoFolder, id_ok
from .settings import HoldSettings, HoldSettingsError

NO_LOST_DEVICE = (
    "端末を全部無くした人へ鍵を足す命令（§5.27 の 11）は、まだありません。今は作らない事にしています。"
)
CONFIRM = "消す"


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m seed.hold.admin",
        description="預かりの管理。口座を作る・止める・消す・量を見るだけで、記録の中身は読みません。",
        epilog=NO_LOST_DEVICE,
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("enrol", help="登録用のコードを一度だけ出す（新しい口座を作るだけ）")
    e.add_argument("nick", help="新しい口座の呼び名")
    e.add_argument("--days", type=int, default=7, help="期限の日数（既定 7）")
    sub.add_parser("list", help="人の id、呼び名、状態、使っている量")
    for name, text in (
        ("usage", "使っている量"),
        ("suspend", "止める"),
        ("unsuspend", "止めたのを戻す"),
    ):
        sub.add_parser(name, help=text).add_argument("id")
    d = sub.add_parser("delete", help="消す（すぐに消え、取り消せない）")
    d.add_argument("id")
    d.add_argument("--yes", action="store_true", help="確かめの一言を飛ばす")
    return p


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def main(
    argv: list[str] | None = None,
    env: dict | None = None,
    ask: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
    err: Callable[[str], None] = lambda s: print(s, file=sys.stderr),
) -> int:
    args = _parser().parse_args(argv)
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        # root で打つと、新しく出来る台帳が root の物になり、サービスが書けなくなる（検-096 の 6）
        err("root では打ちません。預かりの利用者で打ってください（例 sudo -u seedhold …）。")
        return 2
    try:
        settings = HoldSettings.from_env(env)
        settings.make_dirs()
    except HoldSettingsError as e:
        err(f"設定: {e}")
        return 2
    ctx = HoldContext(settings, env=env)
    people = ctx.people

    if args.cmd == "enrol":
        try:
            code = issue_enrol_code(settings, args.nick, args.days)
        except ValueError as e:
            err(str(e))
            return 2
        ctx.audit(None, "admin.enrol", "")
        out(f"登録用のコード（{args.days} 日、一度だけ）: {code}")
        out("この値はここにしか出ません。渡す人に、/enrol の頁の欄に打ってもらってください。")
        return 0

    if args.cmd == "list":
        rows = sorted(people._entries().items(), key=lambda kv: kv[1].get("created", ""))
        for pid, e in rows:
            n = people.stored_bytes(pid)  # 止めた人も（中身は読まない。§5.27 の 12）
            used = _size(n) if n is not None else "-"
            out(f"{pid}\t{e.get('nick', '')}\t{e['state']}\t{used}")
        ctx.audit(None, "admin.list", "")
        return 0

    pid = args.id
    if not id_ok(pid):
        err("人の id の形が違います")
        return 2
    try:
        if args.cmd == "usage":
            n = people.stored_bytes(pid)
            if n is None:
                raise NoFolder("missing")
            out(_size(n))
        elif args.cmd == "suspend":
            people.suspend(pid)
            out(f"{pid} を止めました")
        elif args.cmd == "unsuspend":
            people.unsuspend(pid)
            out(f"{pid} を戻しました")
        elif args.cmd == "delete":
            if people.get(pid) is None:
                raise NoFolder("unknown")
            if (
                not args.yes
                and ask(f"{pid} の記録を全部消します。消すなら「{CONFIRM}」と打ってください: ").strip()
                != CONFIRM
            ):
                out("消しませんでした")
                return 1
            try:
                people.delete_person(pid, ctx.tokens, ctx.passkeys_path, forget=forget_elsewhere(ctx, None))
            except OSError as e:
                ctx.audit(pid, "admin.delete", f"途中で止まった: {type(e).__name__}")
                err(
                    f"{pid}: 消す途中で止まりました。もう一度打つか、サービスを起こし直すと、続きから消えます。"
                )
                return 1
            out(f"{pid} を消しました")
    except NoFolder as e:
        err(f"{pid}: できません（{e.reason}）")
        return 1
    ctx.audit(pid, f"admin.{args.cmd}", "")
    return 0


if __name__ == "__main__":
    sys.exit(main())
