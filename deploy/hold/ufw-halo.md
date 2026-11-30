<!-- halo の入る向きの守り（設計書 §5.27 の E17、3）。見本。
     置く人: 作者（halo の利用者 niji、sudo）。置き場: halo の ufw（命令で入れる。ファイルは置かない）
     番地は文書用の番地（192.0.2.0/24。halo は 192.0.2.6）で書いた。打つ時は家の網の本当の番地に置き換える。 -->

# halo の ufw を、8443 は Cloudflare から、22 は家の網からにする

halo の入る向きの守りは ufw（`deploy/halo/手順.md` の d）なので、8443 もそこに揃える（検-097 の 6）。nftables の表を別に足す形は取らない。Debian の既定の `/etc/nftables.conf` を読み直すと頭で全部の決まりを消すので、ufw の決まりも一緒に消える。

前提は、手順 d の `default deny incoming`、`IPV6=yes`、`ufw enable`、22 を家の網から通す行が済んでいる事。

通す物は二つだけにする。

1. 8443: Cloudflare の IPv4 の番地の一覧からだけ。一覧は https://www.cloudflare.com/ips/ （IPv4 の行だけの物は https://www.cloudflare.com/ips-v4 ）。家の router でも同じ一覧で絞る（`docs/預かりの配備.md` §2）。ここでも絞るのは、router の設定を誤った日や、家の網の中の機械から繋がれた時の、もう一枚。IPv6 の一覧は足さない。halo の名の DNS は A の記録だけで（`cloudflare.md`）、Cloudflare は IPv4 で繋いでくる。halo の IPv6 のグローバルの番地には、`default deny incoming` だけが掛かる。
2. 22: 家の網からだけ（今の通り）。

Cloudflare の番地で絞るだけでは、ほかの Cloudflare の客からも来られる。そこは Caddy の名乗りの確かめ（名ごとの Authenticated Origin Pulls）が受け持つ（`Caddyfile`）。

## 入れる

halo で、利用者 niji が打ちます。

今の形を見て、控えます。

```bash
sudo ufw status numbered
```

Glimmer と絵の口（11444、11445）を家の網に通していた行を消します（`deploy/halo/手順.md` の d で入れた行。二つのサービスは止めたまま）。

```bash
sudo ufw delete allow from 192.0.2.0/24 to any port 11444 proto tcp
```

```bash
sudo ufw delete allow from 192.0.2.0/24 to any port 11445 proto tcp
```

Cloudflare の IPv4 の一覧の行ごとに、次の一行を打ちます（`<範囲>` を一覧の一行に替えて、行の数だけ）。

```bash
sudo ufw allow proto tcp from <範囲> to any port 8443 comment 'cloudflare'
```

一覧は時々変わります。増えた範囲から来た繋ぎは届かず、Cloudflare は 522 を返します。一覧を見直した時は、増えた行を同じ形で足し、無くなった行を `sudo ufw delete allow proto tcp from <範囲> to any port 8443` で消します。router の側も同じ様に直します。

IPv6 の近所の探し（neighbor solicitation と advertisement、router advertisement）は、ufw の `/etc/ufw/before6.rules` が自分の決まりより先に通している。この行を消さない（消すと、家の中の IPv6 の繋ぎが時々切れる）。

## 確かめ

halo で、利用者 niji が打ちます。

```bash
sudo ufw status verbose
```

出る物: `Default: deny (incoming)`。8443 の行は全部 `cloudflare` の注が付き、相手が Cloudflare の範囲（`Anywhere` でない）。22 の行の相手は `192.0.2.0/24`。11444 と 11445 の行は無い。`(v6)` の行に 8443 は無い。

```bash
grep '^IPV6=' /etc/default/ufw
```

出る物: `IPV6=yes`。

```bash
sudo ss -ltnp
```

出る物: 外向き（`0.0.0.0`、`*`、`[::]`）で聞いているのは、ssh の 22 と、caddy の 8443 だけ。11444、11445、80、2019 は無い。

家の網の別の機械で、繋がらない事を見ます（ufw が落とすので、5 秒待って `000` が出ます）。

```bash
curl -sk -m 5 -o /dev/null -w '%{http_code}\n' https://192.0.2.6:8443/
```
