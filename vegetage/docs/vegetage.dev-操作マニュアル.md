# vegetage.dev と aiseed.page の操作マニュアル

vegetage.dev(Vegetage の公開サイト)を更新・確認・公開するための手順と、aiseed.page(飛ばすだけのサイト)の手順。
コマンドはすべて **seed の根**で実行する。表の中のパスは `vegetage/` から数える。

- 2026-12-08 に、辞典は aiseed.page から vegetage.dev へ移る事になった。aiseed.page の名は持ち続け、印刷した QR のために vegetage.dev へ飛ばす役だけを残す(作者 12-08)
- 作ったもの・決めたことの経緯: aiseed-dev/vegetage の履歴にある `natural-farming/README.md`(seed には移していない)
- ビルダーの細かい仕様: [`../web/README.md`](../web/README.md)
- aiseed.page に置く物: [`../web/aiseed-page/README.md`](../web/aiseed-page/README.md)

---

## 1. サイトの構成

vegetage.dev は `vegetage/web/site/` をそのまま配信する静的サイト。`web/site/` はビルドで作るもので、git では管理しない。

| URL | 中身 | 正本(ここを直す) | ビルダー |
|---|---|---|---|
| `/` | トップ(入口) | `web/build.py` の中 | `web/build.py` |
| `/vegetables/` | 世界の伝統野菜辞典(332種) | `frontend/vegetage/assets/data/` | `web/build_dict.py` |
| `/italian/` | イタリア野菜図鑑(69種) | `web/italian/` | `web/build.py` |
| `/natural-farming/` `/light-farming/`(`full/` `full-2/`) `/gallery/` `/about/` | 自然農法の読みもの | `web/pages/` | `web/build_pages.py` |
| `/phosphorus-and-farming/` と 10 章 | 連載「リン資源枯渇と自然農法」 | `web/pages/phosphorus-and-farming/` | `web/build_pages.py` |
| `/en/…` | 上の読みものの英語版 | `web/pages/en/` | `web/build_pages.py` |
| `/images/IMG_*.jpg` | 読みものの写真 | `web/pages/images/` | `web/build_pages.py` |

| サイト | 置く物 | Cloudflare Pages のプロジェクト |
|---|---|---|
| `vegetage.dev` | `vegetage/web/site/`(ビルドで作る) | **`vegetage`** |
| `aiseed.page` | `vegetage/web/aiseed-page/`(ビルド不要。飛ばすだけ) | **`aiseed-page`**(4 章の B で作る) |
| (古い物)`vegitage.pages.dev` | ハッカソン版の Flutter アプリ | `vegitage`。4 章が済んで落ち着いたら消す |

---

## 2. いつもの流れ

```bash
python3 vegetage/web/build_all.py                            # 1. ビルド(3つのビルダーをまとめて流す)
python3 vegetage/web/check_site.py                           # 2. リンク切れチェック
python3 -m http.server 8099 --directory vegetage/web/site    # 3. http://localhost:8099 で目視
cf-publish vegetage/web/site --project vegetage --dry-run    # 4. 送るものを確認
cf-publish vegetage/web/site --project vegetage              # 5. 公開(vegetage.dev)
```

- 5 の公開は、外部に出す操作なので**人が実行する**(Claude に頼むときは、その都度「公開して」と伝える)。
- git の push も、人が中身を確認してから行う。
- 公開後、`https://vegetage.dev/` と直したページを開いて確認する。
- いつもの更新で aiseed.page を出し直す事はない。aiseed.page は飛ばすだけなので、4 章の B で一度出せば済む。

### 公開前の目視チェック

- トップの4つの入口(野菜辞典・イタリア図鑑・自然農法・連載)が開く
- 直したページが表示され、写真が出る
- スマホ幅でも横にはみ出さない
- 英語版があるページでは、右上の English / 日本語 で切り替わる

---

## 3. 中身を直す

### 読みもの(自然農法・Light Farming・畑の記録・私たちのアプローチ)

`web/pages/<パス>.md` を直す。先頭の `---` で囲まれた部分がフロントマター。

```yaml
---
lang: ja
title: 自然農法とは                # ページの見出し・<title>
subtitle: 福岡正信の哲学と……        # 見出しの下の一文
label: About Natural Farming       # 見出しの上の小さな英字(なくてもよい)
description: ……                    # 検索結果・SNS に出る説明
image: /images/IMG_3141.jpg        # 見出しの背景写真・SNS の画像
---
```

- 本文は普通の Markdown。写真は `![説明](/images/IMG_xxxx.jpg)`。
- 見出し(`##`)が3つ以上あると、右側に目次が付く。
- 畑の記録の写真の並び(`<div class="gallery-grid">…</div>`)は HTML のまま書く。
- 英語版は `web/pages/en/` の同じ名前のファイル。片方だけ直したら、もう片方も直すか確認する。

### 新しいページを足す

`web/pages/<新しいパス>.md` を作るだけで `/<新しいパス>/` ができる。
英語版も作るなら `web/pages/en/<新しいパス>.md`。日英が揃うと切替リンクが自動で付く。
ヘッダーのメニューに出したいときは `web/build_pages.py` の `NAV` に足す。

### 連載の章

- 章の本文: `web/pages/phosphorus-and-farming/<slug>.md`(英語は `en/` の下)
- 章の順番: `web/pages/phosphorus-and-farming/index.md` の `chapters:`
- 目次に出る名前と説明: 各章のフロントマターの `toc_title` と `summary`
- **既存の章の slug(ファイル名)は変えない。** aiseed.dev からの転送が slug をそのまま使っている。

### 写真を足す

1. `web/pages/images/` に置く(長辺 1600px 程度に縮めてから。1 枚 25MB が上限)
2. 本文やフロントマターから `/images/ファイル名` で参照する

### イタリア図鑑

`web/italian/` を直す。手順は [`../research/README.md`](../research/README.md) の「作物を1つ追加・更新する手順」。

### 野菜辞典

`frontend/vegetage/assets/data/` の JSON を直す。アプリ(iOS/Android)も同じ JSON を読むので、アプリへの影響も確認する。

---

## 4. 初めて切り替えるとき(1回だけ)

今の aiseed.page は、古い Cloudflare Pages のプロジェクト **`vegitage`**(ハッカソン版の Flutter アプリ)を配信している。
**A(vegetage.dev を出す)を先に、B(aiseed.page を飛ばす役にする)を後に**行う。逆にすると、QR の行き先がまだ無い間ができる。
Cloudflare のダッシュボードでの操作と `cf-publish` の公開は、作者が行う。

### A. vegetage.dev を出す

1. vegetage.dev を Cloudflare に置く。ダッシュボード → Websites に `vegetage.dev` が無ければ、Add a site で足す。
   よそで取ったドメインなら、取った所のネームサーバーを Cloudflare が示す物に替える(効くまで数時間かかる事がある)
2. 2 章の 1〜5 を行う。初回の `cf-publish` でプロジェクト `vegetage` が作られる(もうあれば、そこへ出る)
3. `https://vegetage.pages.dev/` で、トップ・`/natural-farming/`・`/phosphorus-and-farming/`・`/vegetables/`・`/italian/` を確認する
4. Workers & Pages → **`vegetage`** → Custom domains → Set up a custom domain → `vegetage.dev`
   (同じアカウントにドメインがあれば、DNS は自動で設定される。`www.vegetage.dev` も使うなら、同じ所で足す)
5. `https://vegetage.dev/` が開く事と、QR の形の URL を試す:
   `https://vegetage.dev/#/vegetables/カーボロネロ` → 辞典のカーボロネロのページへ移る

### B. aiseed.page を飛ばす役にする(A が済んでから)

```bash
cf-publish vegetage/web/aiseed-page --project aiseed-page --dry-run   # 1. 送るものを確認(index.html・_redirects・README.md)
cf-publish vegetage/web/aiseed-page --project aiseed-page             # 2. 公開(プロジェクト aiseed-page ができる)
```

3. `https://aiseed-page.pages.dev/italian/` を開き、`https://vegetage.dev/italian/` へ飛ぶ事を確認する
4. Workers & Pages → **`vegitage`** → Custom domains → `aiseed.page` → Remove domain
5. Workers & Pages → **`aiseed-page`** → Custom domains → Set up a custom domain → `aiseed.page`
6. 確認する:
   - `curl -sI https://aiseed.page/italian/` が `301` で、`location: https://vegetage.dev/italian/`
   - ブラウザーで `https://aiseed.page/#/vegetables/カーボロネロ` → vegetage.dev のカーボロネロのページ
7. website 側(aiseed.dev)に、切り替えが済んだことを知らせる → 7 章

4 と 5 の間の数分は、aiseed.page が表示されない。

### 元に戻すとき

- B を戻す: 5 で付けた `aiseed.page` を `aiseed-page` から外し、`vegitage` に付け直す(ハッカソン版に戻る)
- A は、ほかのドメインに触らないので、戻す必要は無い

### 古いプロジェクトの後片付け(落ち着いてから)

Workers & Pages → `vegitage` → Settings → Delete project。
Cloudflare Pages はプロジェクト名を変えられないので、「改名」ではなく「新しく作って移す」形になっている。

---

## 5. 古いアプリの URL

ハッカソン版アプリの QR コードは `https://aiseed.page/#/vegetables/<id>` を指して印刷済み。
`#` から後ろはサーバーに届かないので `_redirects` では扱えない。次の二段で振り替える。

1. aiseed.page の `_redirects`(`web/aiseed-page/`)が、すべての道を vegetage.dev の同じ道へ 301 で飛ばす。ブラウザーは `#/vegetables/<id>` を付けたまま `https://vegetage.dev/` を開く
2. vegetage.dev のトップページ(`web/build.py` の `build_root_index`)の JavaScript が、下の表の通りに振り替える

`web/aiseed-page/index.html` にも同じ JavaScript があり、`_redirects` が効かなかった時の予備になる。

| 古い URL | 移る先 |
|---|---|
| `/#/vegetables` | `/vegetables/` |
| `/#/vegetables/<名前>` | `/vegetables/<名前>.html` |
| `/#/vegetables/<別名>`(Goma など) | 辞典の転送ページ経由で正しい品目へ |

トップページを書き換えるときは、この JavaScript を消さないこと。

---

## 6. 注意

- **`web/site/` を丸ごと消さない。** 各ビルダーは自分の出力だけを消して作り直す。全部作り直したいときは `build_all.py` を流す。
- **Flutter の Web 版は、もうどこにも出さない。** `cf-publish build/web --project vegetage` を流すと、vegetage.dev が Flutter アプリで上書きされる。[`web-publish.md`](web-publish.md) は旧手順。
- **`--project` を取り違えない。** `vegetage/web/site` は `vegetage`、`vegetage/web/aiseed-page` は `aiseed-page`。逆にすると、vegetage.dev が飛ばすだけのサイトになる。
- **ライセンス**: 読みものの文章も辞典のデータも CC BY 4.0(作者 12-08 にそろえた)。データのフォルダーごとに LICENSE を置いている。コードは AGPL-3.0-or-later。
- **個人情報**: 協力者の名前や、その人の事業の予定をリポジトリに書かない。
- **Light Farming の全訳**(`/light-farming/full/`、`/full-2/`)は、Christine Jones 博士の許可を得た翻訳。冒頭の「翻訳について」を消さない。

---

## 7. aiseed.dev(website)との関係

自然農法のページは aiseed.dev から移してきたもので、URL は**パスがそのまま**(ドメインだけ変わる)。
移す先は、はじめ aiseed.page の予定だったが、vegetage.dev に替わった(12-08)。

| aiseed.dev | vegetage.dev |
|---|---|
| `/natural-farming/` | `/natural-farming/` |
| `/light-farming/`、`/light-farming/full/`、`/full-2/` | 同じ |
| `/gallery/`、`/about/` | 同じ |
| `/phosphorus-and-farming/<slug>/` | 同じ |
| `/en/…` | 同じ |

- 切り替え(4 章の A)が済んで配信を確認してから、website 側で旧ページの削除と 301(行き先は `https://vegetage.dev/…`)を行う。**順番を逆にしない**(先に 301 を張るとリンク切れになる)。
- website 側の作業: `_redirects`(フォルダごとの splat 転送)、共通メニューのリンク、sitemap、about の書き直し。
- 肥料・自然農法のブログ(004・013・044・045・006)と構造分析(1-03・3-05)は aiseed.dev に残る。こちらのページからは `https://aiseed.dev/…` でリンクしている。

---

## 8. 困ったとき

| 症状 | 確認すること |
|---|---|
| `cf-publish` が認証エラー | `~/.config/cloudflare/pages.env` に `CLOUDFLARE_API_TOKEN` と `CLOUDFLARE_ACCOUNT_ID` があるか。トークンは「Cloudflare Pages: 編集」権限 |
| `cf-publish` が見つからない | `pip install --user cf-publish`(または `/home/dev/dev/cf-publish` から `pip install -e .`) |
| 直したのに反映されない | `build_all.py` を流したか。ブラウザのキャッシュ(再読み込み)。公開まで済んでいるか |
| `check_site.py` がリンク切れを出す | 表示された URL の参照元ページを開き、リンク先のパスを直す。移していないページは `https://aiseed.dev/…` で書く |
| aiseed.page が飛ばない | 4 章 B の 4・5 で、`aiseed.page` が `aiseed-page` に付いているか。`vegetage/web/aiseed-page/_redirects` が送られたか(`--dry-run` で見る) |
| 写真が出ない | `web/pages/images/` にあるか。参照が `/images/…`(先頭の `/` あり)か |
| ビルドが「章が見つかりません」で止まる | `chapters:` にある slug と、章のファイル名が一致しているか |
