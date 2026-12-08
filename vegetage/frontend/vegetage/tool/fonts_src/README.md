# fonts_src — 字形の元のフォント（git には入れない）

`tool/subset_fonts.py` が読む元のフォント。重い（2 本で 9.3 MB）ので repo には入れず、使う時に取り直してここに置く。
抜き出した物（`assets/fonts/`）は repo に入っていて、アプリはそれを使う。元が要るのは、野菜のデータを足して字形を作り直す時だけ。

| 置く名前 | 中身 | sha256（入れていた版） |
|---|---|---|
| `BIZUDPGothic-Regular.ttf` | BIZ UDPGothic Regular、Version 1.051 | `258d7156c165f2ff774b6efee637c22c3b950de0d8a10e501137061bc8085d01` |
| `BIZUDPGothic-Bold.ttf` | BIZ UDPGothic Bold、Version 1.051 | `30eba52fc837e8b62c97d4b82e6706583149fb7294e3712dd71a655eaea80a90` |

取り直す先:

- Google Fonts の頁: https://fonts.google.com/specimen/BIZ+UDPGothic （「Get font」→ zip の中の `BIZUDPGothic-Regular.ttf` と `BIZUDPGothic-Bold.ttf`）
- 版を固定するなら、作者の repo の v1.051: https://github.com/googlefonts/morisawa-biz-ud-gothic/releases

Google Fonts の頁から取ると、新しい版になっている事がある。新しい版で作り直しても構わないが、その時は上の表の版と sha256 を書き替える。

ライセンスは SIL Open Font License 1.1（`OFL-BIZUDPGothic.txt`。これは repo に入れておく）。
