<!-- 預かりの機械（初めは halo）の入る向きの守り（設計書 §5.27 の 2、7）。見本。
     置く人: 作者（root の作業）。置き場: halo の ufw（命令で入れる。ファイルは置かない）
     <…> は置く時に置き換える印。 -->

# halo の ufw に、預かりの線を足す

halo の入る向きの守りは ufw（`deploy/halo/手順.md` の d）なので、預かりの線もそこに揃える（検-097 の 6）。nftables の表を別に足す形は取らない。ufw の決まりに線の 443 が無ければ線が ufw で落ち、Debian の既定の `/etc/nftables.conf` を読み直すと頭で全部の決まりを消すので、ufw の決まりも消える。

足す物は二つだけ。前提は、手順 d の `default deny incoming`、`IPV6=yes`、`ufw enable` が済んでいる事。

1. 入る向き: 線（`wghold`）の deb2 の番地から、halo の線の番地の 443 だけ。
2. 出る向き: halo から線の上で新しく繋ぐ物を断る（預かりに入られても、公開のサーバーへ広がらない。§5.27 の 7）。ufw は、出る向きも、来た繋ぎへの答え（established）を自分の決まりより先に通すので、deb2 から来た繋ぎへの答えは通る。

```bash
sudo ufw allow in on wghold from <deb2 の線の番地> to <halo の線の番地> port 443 proto tcp comment 'seed hold: deb2 から'
sudo ufw deny out on wghold to any comment 'seed hold: halo から deb2 へは新しく繋がない'
```

外から入る口は作らない。家の router に転送を作らない。IPv6 のグローバルの番地にも、上の二つのほかは何も足さない（`default deny incoming` が IPv6 にも掛かる）。seed hold は Caddy とだけ unix socket で話すので、lo からその口へ通す行は要らない（TCP の口が無い）。線は halo から張る（deb2 へ出る UDP。`wghold` の口でなく外の口を通る）ので、出る向きの上の行には掛からない。

IPv6 の近所の探し（neighbor solicitation と advertisement、router advertisement）は、ufw の `/etc/ufw/before6.rules` が自分の決まりより先に通している。この行を消さない（消すと、家の中の IPv6 の繋ぎが時々切れる）。

## 確かめ

```bash
sudo ufw status verbose                  # Default: deny (incoming)。上の二行が在る
sudo ufw status numbered                 # 443 を通す行が、wghold と deb2 の番地に絞られている（Anywhere でない）
grep '^IPV6=' /etc/default/ufw           # IPV6=yes
sudo ss -ltnp | grep ':443 '             # Caddy が <halo の線の番地>:443 だけで聞いている（0.0.0.0 や [::] でない）
sudo ss -lxp | grep seed-hold            # seed hold の口は unix socket だけ
```

ほかの機械から:

```bash
# 家の LAN の別の機械から: 繋がらない（halo の LAN の番地の 443 は誰も聞いておらず、ufw も断る）
curl -sk -m 5 -o /dev/null -w '%{http_code}\n' https://<halo の LAN の番地>/
# deb2 から: TLS は始まるが、名乗りの証明書（Cloudflare の物）が無いので断られる（届くのは線の番地だけ）
curl -sk -m 5 --resolve <預かりの名>:443:<halo の線の番地> https://<預かりの名>/
```

halo から deb2 へ新しく繋げない事（halo で）:

```bash
curl -s -m 5 -o /dev/null -w '%{http_code}\n' http://<deb2 の線の番地>/     # 000（繋がらない）
```
