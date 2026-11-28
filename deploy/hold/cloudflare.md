<!-- 預かり（seed hold）の Cloudflare の設定の表（設計書 §5.27 の 1〜7）。見本。
     置く人: 作者（Cloudflare の口座での作業。作る順の (4)）。置き場: Cloudflare の管理の画面（aiseed.dev の zone）
     <…> は置く時に置き換える印。証明書、鍵、API の token、口座の番号はここに書かない。 -->

# 預かりの名の Cloudflare の設定

預かりの名（例 `<預かりの名>`）ごとに一つずつ置く。公開の seed の名とは混ぜない（§5.27 の 1）。「なぜ」の番号は設計書 §5.27 の項。

| 項目 | 置く値 | なぜ | 置いた後の確かめ |
|---|---|---|---|
| DNS の記録 | `<預かりの名>` の A の記録 → deb2 の IPv4、proxied（橙の雲）。AAAA は置かない | 2: 繋ぎは Cloudflare を通して deb2 の 8443 へ。deb2 の nftables は IPv4 だけを線の先へ流す | `dig <預かりの名>` が Cloudflare の番地を返す。deb2 の番地が出ない |
| SSL の形 | Full (strict)。zone の全体が別の形なら、Configuration Rules の SSL を `Strict` にして預かりの名に掛ける | 2: Full は元の証明書を確かめないので、deb2 に入った者が 8443 を自分の証明書で開ける | deb2 の 8443 でわざと別の証明書（自分で署名した物）を出し、`curl -sI https://<預かりの名>/` が 526 になる。手と、戻した事の確かめは下の「526 の試し」 |
| Always Use HTTPS | 入れる（zone の設定。zone の全体に掛けたくなければ、預かりの名だけの Redirect Rules で http → https） | 2: 平文の要求を元へ送らない | `curl -sI http://<預かりの名>/` が 301 で `https://` を指し、元へは届かない |
| Origin Rules | 預かりの名（`http.host eq "<預かりの名>"`）だけ、元の口（destination port）を 8443 に | 2: deb2 は 8443 を開かずに線の先へ流す。deb2 の Caddy の設定は変えない | `curl -sI https://<預かりの名>/` に seed hold の答え（入口の頁）が届き、deb2 の 443（公開の seed）の答えでない。http の要求にも口の替えが掛かるかを試す（§5.27 の 2） |
| Authenticated Origin Pulls（名ごと） | 作者の CA で署名した葉の証明書と鍵を、名ごとの所に置き、預かりの名に結ぶ。halo の Caddy は作者の CA を信じる（Caddyfile の `client_auth`） | 3: 相手が Cloudflare の自分の zone である事を確かめる。Cloudflare の番地で絞るだけでは、ほかの Cloudflare の客からも来られる | deb2 から線の上の halo の 443 へ、証明書を出さずに繋ぐと TLS で断られる（deb2 で `curl -k --resolve <預かりの名>:443:<halo の線の番地> https://<預かりの名>/` が失敗）。名を付けずに繋いでも（deb2 で `openssl s_client -connect <halo の線の番地>:443 -noservername`）、別の名で繋いで Host だけ預かりの名にしても（deb2 で `curl -k --resolve other.invalid:443:<halo の線の番地> -H 'Host: <預かりの名>' https://other.invalid/`）、どちらも断られる（TLS の誤りか 421。seed hold の答えが来ない）。Cloudflare を通すと届く。証明書の切れる日の知らせを受ける |
| Origin CA の証明書 | 預かりの名一つだけの証明書（`*.aiseed.dev` にしない）を Cloudflare の口座から出し、halo の Caddy に置く（鍵は halo の root だけ） | 2、3: 預かりの名の証明書を deb2 が持たない | deb2 で `openssl s_client -connect <halo の線の番地>:443 -servername <預かりの名>` の証明書の名が預かりの名一つ（client_auth で断られても、証明書は見える） |
| Cache Rules | 預かりの名（`http.host eq "<預かりの名>"`）を Bypass cache（覚えない） | 5: Cloudflare は URL の拡張子（zip、jpg、mp4 など）で答えを覚え、ほかの人に配る。seed hold と Caddy の `Cache-Control: no-store` に重ねる | 同じ URL を二度取って、`cf-cache-status` が `HIT` にならない（`DYNAMIC` か `BYPASS`）。拡張子の付いた道（例 `/x.jpg`）でも同じ |
| WAF の規則（custom rules、Block） | `(http.host eq "<預かりの名>" and (http.request.uri.path eq "/mcp" or starts_with(http.request.uri.path, "/mcp/") or starts_with(http.request.uri.path, "/.well-known/oauth-")) and not ip.src in {160.79.104.0/21 153.61.208.0/20})` | 6: `/mcp` と認可の情報の頁は、Anthropic の番地だけ（門ではない。門は token）。`/register` と `/token` は、置いて記録で出元を見てから絞る | 手元の回線から `curl -s -o /dev/null -w '%{http_code}' https://<預かりの名>/mcp` が 403。Claude のアプリから connector が繋がる。範囲の変わりを見る所は運用マニュアル |
| CAA | `<預かりの名> CAA 0 issue "<認証局>; accounturi=<口座の URI>; validationmethods=dns-01"`（RFC 8657）。出せる認証局、口座、確かめの仕方を絞る | 2: Full (strict) は世間の認証局の証明書も受けるので、deb2 の者が預かりの名の証明書を取れない形が要る | `dig <預かりの名> caa +short` で、Cloudflare が表の証明書のために自動で足した記録（口座の絞り無しの物）が混ざっていないかを見る（下の注）。預かりの名の証明書の発行を Certificate Transparency の記録で見張る |

## 526 の試し（deb2 で。作者の作業）

Cloudflare が元の証明書を確かめている事を、わざと違う証明書を出して見る（§5.27 の 2）。流す決まりを一時に外すので、試しの間は預かりに入れない。

```bash
sudo nft list table inet seed_hold > /root/seed_hold.before.nft        # 前の形を控える
sudo nft flush chain inet seed_hold prerouting                          # 8443 を線の先へ流すのを止める
sudo nft flush chain inet seed_hold input                               # 8443 を deb2 で受けられる様に
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 1 \
  -subj "/CN=<預かりの名>" -keyout /tmp/self.key -out /tmp/self.crt
sudo openssl s_server -accept 8443 -cert /tmp/self.crt -key /tmp/self.key -www   # 別の端末で。Ctrl-C で止める
```

ほかの機械から `curl -sI https://<預かりの名>/` が 526 になる事を見る。済んだら:

```bash
# s_server を Ctrl-C で止めてから
rm /tmp/self.key /tmp/self.crt
sudo nft -f /etc/nftables.d/seed-hold.nft                               # 置いた形に戻す（table を作り直す）
sudo nft list table inet seed_hold | grep -c 'dnat ip to'                # 1（流す決まりが戻った）
sudo nft list table inet seed_hold | grep 'tcp dport 8443 drop'          # 在る
sudo ss -ltnp | grep ':8443 '                                            # 何も出ない（deb2 は 8443 で聞いていない）
curl -sI https://<預かりの名>/                                            # seed hold の答え（526 でない）
rm /root/seed_hold.before.nft
```

## 注

- **Cloudflare が自動で足す CAA。** Cloudflare は、Universal SSL を使っていて zone に CAA を一つでも置くと、表の証明書を出せる様に、自分の使う認証局の CAA を自動で足す（画面には出ず、`dig` で見える）。足された記録に `accounturi` が無ければ、その認証局のほかの口座からも出せるので、上の絞りが効かない。表の証明書を誰の口座で出すか（`accounturi` に書ける値が在るか）と合わせて、置く時に Cloudflare の文書と `dig` で確かめる（§5.27 の 2）。
- **deb2 が今持っている Origin CA の証明書（作者の作業）。** deb2 の Caddy は Cloudflare の Origin CA の証明書を使う（`deploy/Caddyfile` の頭の注）。作る時の既定（`*.aiseed.dev` と `aiseed.dev`）のままなら、預かりの名にも通り、Full (strict) はそれを受ける。deb2 に入った者が流す決まりを外し、8443 をその証明書で開けば、預かりの通り道を読める。CAA は世間の認証局を絞る物で、Origin CA の証明書は止められない。手: Cloudflare の SSL/TLS → Origin Server で、deb2 用の証明書を、公開の名だけ（例 `seed.aiseed.dev`。預かりの名を含まず、`*.aiseed.dev` でない物）で作り直して deb2 の Caddy に置き、古い物を取り消す（Revoke）。その後、Origin Server の証明書の一覧で、預かりの名に通る物が預かりの機械の一枚だけである事を見る（検-097 の 3）。
- **`*.aiseed.dev` の証明書。** 名の CAA は `*.aiseed.dev` のワイルドカードの証明書を止めない（ワイルドカードは親の `aiseed.dev` の CAA で決まる）。deb2 が `*.aiseed.dev` の証明書や、それを作れる Cloudflare の API の token を持っていない事を、作者が先に見る（§5.27 の 2）。
- **8443 と Free の plan。** Cloudflare の口の頁は 8443 を既定で通す HTTPS の口に挙げる。Free の plan で元の口として通るかは、置く時に試す（§5.27 の「まだ決めていない事」）。
- **Cloudflare は中身を読める位置にいる。** 預かる人に渡す頁に、通り道（Cloudflare、公開のサーバー、預かりの機械）とそれぞれが何を読めるかを書く（§5.27 の 4）。

## 出典

- Authenticated Origin Pulls https://developers.cloudflare.com/ssl/origin-configuration/authenticated-origin-pull/ 、名ごとの置き方 https://developers.cloudflare.com/ssl/origin-configuration/authenticated-origin-pull/set-up/per-hostname/
- Origin Rules https://developers.cloudflare.com/rules/origin-rules/features/
- Origin CA https://developers.cloudflare.com/ssl/origin-configuration/origin-ca/
- Full (strict) https://developers.cloudflare.com/ssl/origin-configuration/ssl-modes/full-strict/ 、Configuration Rules の SSL https://developers.cloudflare.com/rules/configuration-rules/settings/
- 覚える既定 https://developers.cloudflare.com/cache/concepts/default-cache-behavior/ 、Cache Rules https://developers.cloudflare.com/cache/how-to/cache-rules/settings/
- WAF の custom rules https://developers.cloudflare.com/waf/custom-rules/ 、`starts_with` https://developers.cloudflare.com/ruleset-engine/rules-language/functions/
- CAA https://developers.cloudflare.com/ssl/edge-certificates/caa-records/ 、RFC 8657 https://www.rfc-editor.org/rfc/rfc8657
- 口 https://developers.cloudflare.com/fundamentals/reference/network-ports/
- Cloudflare の番地の一覧 https://www.cloudflare.com/ips/
- Anthropic の番地 https://platform.claude.com/docs/en/api/ip-addresses
