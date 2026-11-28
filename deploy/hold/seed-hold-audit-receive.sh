#!/bin/bash
# 預かりの機械から送られた記録の増えた分を、受ける機械の追記だけのファイルに足す（設計書 §5.27 の 31）。見本。
# 置く人: 作者（受ける機械の root の作業）。置き場: 受ける機械の /usr/local/lib/seed-hold/audit-receive.sh（root の物、755）
# 送る鍵の authorized_keys の command= で、この命令だけが動く（seed-hold-audit-ship.sh の注）。引数は記録のファイルの道。
# 置く前に（受ける機械の root）:
#   install -d -o <受ける利用者> -m 700 /srv/seed-hold-audit
#   install -o <受ける利用者> -m 600 /dev/null /srv/seed-hold-audit/<預かりの機械の名>.log
#   chattr +a /srv/seed-hold-audit/<預かりの機械の名>.log（追記だけ。受ける利用者も切り詰め・書き替えが出来ない）
#
# 送る側は、送り始めの位置（前に送り終えた所）を命令の引数で渡す（ssh が SSH_ORIGINAL_COMMAND に入れる）。
#   ファイルの大きさ = 位置: 全部を足す
#   ファイルの大きさ > 位置: 前の送りが、覚える前に切れた。もう在る分を読み飛ばし、残りを足す（重ならない）
#   ファイルの大きさ < 位置: 合わない（受ける側の記録が欠けた）。足さずに誤りで止める
set -euo pipefail

log="$1"
off="${SSH_ORIGINAL_COMMAND:-}"
case "$off" in
'' | *[!0-9]*)
	echo "送り始めの位置が数でない" >&2
	exit 2
	;;
esac
size=$(stat -c %s "$log")
if [ "$size" -lt "$off" ]; then
	echo "受ける側の記録（${size} バイト）が送り始めの位置（${off} バイト）より短い。足さない" >&2
	exit 1
fi
# もう在る分（size - off バイト）を読み飛ばし、残りを後ろに足す
tail -c +"$((size - off + 1))" >>"$log"
