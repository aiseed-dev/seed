# aiseed.page — vegetage.dev へ飛ばすだけのサイト

aiseed.page は、2026-12 に辞典を vegetage.dev へ移した後も名前を持ち続け、飛ばす役だけを残す。
ビルドは要らない。このフォルダーをそのまま Cloudflare Pages に出す(手順は `../../docs/vegetage.dev-操作マニュアル.md`)。

| 来た URL | 何が起きるか |
|---|---|
| `https://aiseed.page/<道>` | `_redirects` が `https://vegetage.dev/<道>` へ 301 |
| `https://aiseed.page/#/vegetables/<id>`(印刷した QR) | `_redirects` が `https://vegetage.dev/` へ 301。ブラウザーは `#/vegetables/<id>` を付けたまま開き、vegetage.dev のトップの JS(`web/build.py`)が `/vegetables/<id>.html` へ振り替える |

`index.html` は予備。もし `_redirects` が効かずにトップが開いた時は、同じ JS でここから直接 `https://vegetage.dev/vegetables/<id>.html` へ振り替える。

`<id>` の直し方(前後の空白を取り、`/` を `-` に)は、`index.html` と `web/build.py` のトップの JS で同じにしてある。片方を変えたら、もう片方も変える。

出した後の確かめ:

```bash
curl -sI https://aiseed.page/italian/ | grep -i -E '^HTTP|^location'
```

ブラウザーで `https://aiseed.page/#/vegetables/<辞典にある id>` を開き、vegetage.dev の野菜の頁が出る事も見る。
