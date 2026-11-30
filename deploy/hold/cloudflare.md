<!-- halo の名の Cloudflare の設定の表（設計書 §5.27 の E17、1〜5）。見本。
     置く人: 作者（Cloudflare の口座での作業）。置き場: Cloudflare の管理の画面（aiseed.dev の zone）
     <…> は置く時に置き換える印。証明書、鍵、API の token、口座の番号、家の回線の番地はここに書かない。 -->

# halo の名の Cloudflare の設定

halo に載せる名（初めは預かりの `hold.aiseed.dev`）ごとに、この表を一組ずつ置く。公開の seed の名とは混ぜない（§5.27 の 1）。「なぜ」の番号は設計書 §5.27 の項。

道は、Cloudflare → 家の回線の IPv4 の 8443 → 家の router の転送 → halo の 8443（Caddy）。deb2 と WireGuard は通らない（E17）。

上から順に置く。DNS の記録は最後に置く。先に置くと、Origin Rules の無い間の繋ぎが家の回線の 443（deb2）へ行く。

| 項目 | 置く値 | なぜ | 置いた後の確かめ |
|---|---|---|---|
| Origin CA の証明書 | SSL/TLS → Origin Server → Create Certificate。「自分の鍵と CSR を使う」を選び、halo で作った CSR（`/root/hold.aiseed.dev.csr`）を貼る。名は `hold.aiseed.dev` 一つだけ（`*.aiseed.dev` にしない）。出た証明書を halo の `/etc/caddy/tls/hold.aiseed.dev.pem` に置く（`docs/預かりの配備.md` §1 の 3） | 2: 鍵は halo の外に出ない。名を一つに絞り、ほかの機械の証明書が halo の名に通らない様に | halo で `openssl s_client` を打ち、証明書の名が `hold.aiseed.dev` 一つ（`docs/預かりの配備.md` §4 の 3） |
| SSL の形 | Full (strict)。zone の全体が別の形なら、Configuration Rules の SSL を `Strict` にして halo の名に掛ける | 2: Full は元の証明書を確かめないので、家の網の中で halo の番地を名乗った機械が、自分の証明書で 8443 を開ける | 下の「526 の試し」 |
| Always Use HTTPS | 入れる（zone の設定。zone の全体に掛けたくなければ、halo の名だけの Redirect Rules で http → https） | 2: 平文の要求を元へ送らない | `curl -sI http://hold.aiseed.dev/` が 301 で `https://` を指す |
| Origin Rules | `http.host eq "hold.aiseed.dev"` に、Destination Port の書き替えを 8443 で。Host と SNI は替えない（無料の plan では替えられない） | E17: 家の回線の 443 は deb2 へ転送しているので、halo へは 8443 で来る。Host は替わらないので、halo の Caddy は名で分けられる | `curl -sI https://hold.aiseed.dev/` に halo の Caddy の答え（作り直す前は `502`、本文 `502 Bad Gateway`、`cache-control: no-store`）が届き、deb2 の答えでない |
| Authenticated Origin Pulls（名ごと） | SSL/TLS → Origin Server → Authenticated Origin Pulls → Per-hostname → Upload certificate。halo で作った葉の証明書（`/root/aop-hold/leaf.pem`）と鍵（`/root/aop-hold/leaf.key`）を貼り、証明書の id を控え、Associate Hostnames に `hold.aiseed.dev` を足して Save。済んだら halo の `/root/aop-hold` を消す（`docs/預かりの配備.md` §1 の 4）。zone の全体の Authenticated Origin Pulls は入れなくてよい（名ごとの物が先に効く） | 3: 相手が Cloudflare の自分の zone である事を確かめる。Cloudflare の番地で絞るだけでは、ほかの Cloudflare の客からも来られる | halo で、名乗りの証明書を出さずに 127.0.0.1:8443 に繋ぐと TLS で断られる（`docs/預かりの配備.md` §4 の 4）。Cloudflare を通すと届く。証明書の切れる 30 日前と 14 日前の知らせ（Notifications）を受ける |
| Cache Rules | `http.host eq "hold.aiseed.dev"` を Bypass cache（覚えない） | 5: Cloudflare は URL の拡張子（zip、jpg、mp4 など）で答えを覚え、ほかの人に配る。halo の Caddy と seed hold の `Cache-Control: no-store` に重ねる | 同じ URL を二度取って、`cf-cache-status` が `HIT` にならない（`DYNAMIC` か `BYPASS`）。拡張子の付いた道（例 `/x.jpg`）でも同じ |
| CAA | `hold.aiseed.dev CAA 0 issue "<認証局>; accounturi=<口座の URI>; validationmethods=dns-01"`（RFC 8657）。出せる認証局、口座、確かめの仕方を絞る | 2: Full (strict) は世間の認証局の証明書も受けるので、Cloudflare と halo の間に立った者が halo の名の証明書を取れない形が要る | `dig hold.aiseed.dev caa +short` で、Cloudflare が表の証明書のために自動で足した記録（口座の絞り無しの物）が混ざっていないかを見る（下の注）。halo の名の証明書の発行を Certificate Transparency の記録で見張る |
| DNS の記録 | `hold.aiseed.dev` の A の記録 → 家の回線の IPv4（公開の seed の名と同じ番地）、proxied（橙の雲）。AAAA は置かない | E17: 家の router が 8443 を halo へ転送する。halo の ufw と router は IPv4 の Cloudflare の番地だけを通す | `dig hold.aiseed.dev +short` が Cloudflare の番地を返す。家の回線の番地が出ない |

答えを戻す connector（E15）の Cloudflare の規則（繋いでよい AI の番地の表）は、seed hold を作り直してから足す。

## 526 の試し（halo で、利用者 niji が打ちます）

Cloudflare が元の証明書を確かめている事を、わざと違う証明書を出して見る（§5.27 の 2）。Caddy を止めるので、試しの間は halo の名の全部に入れない。

```bash
sudo systemctl stop caddy
```

```bash
sudo openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 1 -subj "/CN=hold.aiseed.dev" -keyout /root/self.key -out /root/self.crt
```

```bash
sudo openssl s_server -accept 8443 -cert /root/self.crt -key /root/self.key -www
```

家の網の外の機械（スマートフォンの回線など）で、`https://hold.aiseed.dev/` を開くか、次を打ちます。526 が出れば、Cloudflare は元の証明書を確かめています。

```bash
curl -sI https://hold.aiseed.dev/
```

済んだら、halo で s_server を Ctrl-C で止め、戻します。

```bash
sudo rm /root/self.key /root/self.crt
```

```bash
sudo systemctl start caddy
```

```bash
sudo ss -ltnp
```

caddy が 8443 で聞いていれば戻っています。

## 注

- **Cloudflare が自動で足す CAA。** Cloudflare は、Universal SSL を使っていて zone に CAA を一つでも置くと、表の証明書を出せる様に、自分の使う認証局の CAA を自動で足す（画面には出ず、`dig` で見える）。足された記録に `accounturi` が無ければ、その認証局のほかの口座からも出せるので、上の絞りが効かない。表の証明書を誰の口座で出すか（`accounturi` に書ける値が在るか）と合わせて、置く時に Cloudflare の文書と `dig` で確かめる（§5.27 の 2）。
- **deb2 が持つ Origin CA の証明書。** deb2 は家の網の中に在り、halo と同じ網に居る。deb2 の Caddy の Origin CA の証明書（`deploy/Caddyfile` の頭の注）が作る時の既定（`*.aiseed.dev` と `aiseed.dev`）のままなら、halo の名にも通り、Full (strict) はそれを受ける。deb2 に入った者が家の網で halo の番地を名乗り、その証明書で 8443 を開けば、halo への通り道を読める。CAA は世間の認証局を絞る物で、Origin CA の証明書は止められない。手: SSL/TLS → Origin Server で、deb2 用の証明書を公開の名だけ（例 `seed.aiseed.dev`。halo の名を含まず、`*.aiseed.dev` でない物）で作り直して deb2 の Caddy に置き、古い物を取り消す（Revoke）。その後、Origin Server の証明書の一覧で、halo の名に通る物が halo の一枚だけである事を見る（検-097 の 3）。
- **`*.aiseed.dev` の証明書。** 名の CAA は `*.aiseed.dev` のワイルドカードの証明書を止めない（ワイルドカードは親の `aiseed.dev` の CAA で決まる）。deb2 が `*.aiseed.dev` の証明書や、それを作れる Cloudflare の API の token を持っていない事を、作者が先に見る。
- **8443 と Free の plan。** Cloudflare の口の頁は 8443 を HTTPS の口に挙げる。Origin Rules は無料の plan で 10 本まで。Free の plan で元の口として通るかは、Origin Rules の行の確かめで見る。
- **Cloudflare は中身を読める位置にいる。** 預かる人に渡す頁に、通り道（Cloudflare、halo）とそれぞれが何を読めるかを書く（§5.27 の 4）。

## 出典

- Authenticated Origin Pulls https://developers.cloudflare.com/ssl/origin-configuration/authenticated-origin-pull/ 、名ごとの置き方（画面と API の両方、葉の証明書だけ、知らせ） https://developers.cloudflare.com/ssl/origin-configuration/authenticated-origin-pull/set-up/per-hostname/ （11-30 に読んだ）
- Origin Rules https://developers.cloudflare.com/rules/origin-rules/ 、https://developers.cloudflare.com/rules/origin-rules/features/
- Origin CA https://developers.cloudflare.com/ssl/origin-configuration/origin-ca/
- Full (strict) https://developers.cloudflare.com/ssl/origin-configuration/ssl-modes/full-strict/ 、Configuration Rules の SSL https://developers.cloudflare.com/rules/configuration-rules/settings/
- 覚える既定 https://developers.cloudflare.com/cache/concepts/default-cache-behavior/ 、Cache Rules https://developers.cloudflare.com/cache/how-to/cache-rules/settings/
- CAA https://developers.cloudflare.com/ssl/edge-certificates/caa-records/ 、RFC 8657 https://www.rfc-editor.org/rfc/rfc8657
- 口 https://developers.cloudflare.com/fundamentals/reference/network-ports/
- Cloudflare の番地の一覧 https://www.cloudflare.com/ips/
