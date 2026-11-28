#!/bin/bash
# seed hold の記録（SEED_AUDIT）の増えた分を、機械の外の追記だけの置き場へ送る（設計書 §5.27 の 31）。見本。
# 置く人: 作者（root の作業）。置き場: 預かりの機械の /usr/local/lib/seed-hold/audit-ship.sh（root の物、755）
# seed-hold-audit-ship.service が timer で起こす。引数は SEED_AUDIT の道。
#
# 送り方は ssh で、受ける側が「追記するだけ」の命令に縛った鍵（rsync は選ばない）:
#   受ける機械の、受ける利用者の ~/.ssh/authorized_keys に一行
#     restrict,command="/usr/local/lib/seed-hold/audit-receive.sh /srv/seed-hold-audit/<預かりの機械の名>.log" ssh-ed25519 <送る鍵の公開の半分> seed-hold-ship
#   受ける側の命令は seed-hold-audit-receive.sh。受ける側の root が、記録のファイルに chattr +a
#   （追記だけ。受ける利用者も切り詰め・書き替えが出来ない）
# rsync は受ける側で rsync を動かすので、送る鍵に置き換え・消す（--inplace、--delete など）を許さない縛りが
# 一行で書けない。この形なら、預かりの機械の root が送る鍵を使っても、出来るのは後ろに足す事だけで、
# 前に送った行を消す事も読む事も出来ない。
#
# 送る位置は $STATE_DIRECTORY/offset に持つ。前に送った所から、今の大きさまでのバイトをそのまま送るので、
# 受ける側のファイルは元と同じバイトの並びになる（行の途中で切れても、次の分が続きを足す）。
# 送る位置は ssh の命令の引数で受ける側にも渡す。受ける側は、自分のファイルの大きさと比べ、もう在る分を
# 読み飛ばしてから足す。途中で切れて、送った分を覚える前に止まっても、次に同じ所から送り直した分が
# 重ならない（検-097 の 7）。
# 記録が前より短くなっていたら（切り詰め、入れ替え）、送らずに誤りで止まる（journal と単位の失敗に残る）。
set -euo pipefail

audit="$1"
state="${STATE_DIRECTORY:?}/offset"
key="${CREDENTIALS_DIRECTORY:?}/ship-key"

[ -f "$audit" ] || exit 0
off=$(cat "$state" 2>/dev/null || echo 0)
size=$(stat -c %s "$audit")
if [ "$size" -lt "$off" ]; then
	echo "記録が前に送った所（${off} バイト）より短い（${size} バイト）。切り詰めか入れ替えの疑い。送らずに止める" >&2
	exit 1
fi
[ "$size" -gt "$off" ] || exit 0

tail -c +"$((off + 1))" "$audit" | head -c "$((size - off))" |
	ssh -F none -i "$key" \
		-o BatchMode=yes -o StrictHostKeyChecking=yes \
		-o UserKnownHostsFile=/etc/seed-hold/ship-known_hosts \
		-p "<送り先の ssh の口>" "<受ける利用者>@<送り先の番地>" "$off"

echo "$size" >"$state.new"
mv "$state.new" "$state"
