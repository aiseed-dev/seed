# CLAUDE.md — kit(ステップ1軽量キット・AGPL-3.0-or-later)

共通の決まりはリポジトリ直下の CLAUDE.md。
仕様は `docs/reps/kit-v1/docs/step1.md`、使い方は `README.md`。

店に渡して単体で動かす物なので、本体(backend 等)に依存させず、
Python のスクリプトだけで完結させる。

## 規約

- xlsx は openpyxl。様式は名前付きセルで読み、セル座標は書かない(店が列を並べ替えても動くように)
- PDF 取込(`pamphlet.py`)は pdfplumber(任意の依存)。QR が要るなら segno
- 在庫API(`inventory.py`)は標準ライブラリの http.server で最小限に作る。Web フレームワークと DB は入れない
- 読み取れない注文ファイルは「未処理」フォルダへ移す(黙って捨てない)
- カタログ HTML を触るときは `.claude/skills/design` を読む

## 構成

`ledger.py`(台帳)/ `catalog.py`(台帳→HTML)/ `forms.py`(台帳→注文様式)/
`invoice.py`(注文→記帳・請求書)/ `pamphlet.py`(PDF→台帳)/ `inventory.py`(在庫API)/
`templates/` / `tests/`
