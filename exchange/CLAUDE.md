# CLAUDE.md — seed-project(モノレポ)

種の交換アプリ群。ここには全体に共通の決まりを書き、各ディレクトリの
CLAUDE.md にはそのディレクトリだけの決まりを書く。

## 手を付ける前に読むもの

作業に関係する仕様書を読んでから始める。仕様に書かれていない判断は、
推測で埋めずに選択肢を示して確認する。

| 対象 | 仕様 |
|---|---|
| 横断(要件・API・実装計画) | `docs/reps/backend-v1/docs/`(01 要件、03 API、08 実装計画) |
| スキーマ | `backend/db/schema.sql` |
| apps/seed | `docs/reps/seed-v1/docs/04_seed.md` |
| apps/shop | `docs/reps/shop-v1/docs/05_shop.md` |
| admin | `docs/reps/admin-v1/docs/07_admin.md` |
| kit | `docs/reps/kit-v1/docs/step1.md` |
| デザイン | `docs/reps/seed-v1/docs/10_design.md`(UI は `.claude/skills/design`) |

`docs/reps/*/` の CLAUDE.md・REPOS.md は7リポジトリに分けていた頃の記録。
リポジトリ名や `pip install git+…`・git 依存の書き方は今の構成には当てはまらない。

## 共通の決まり

- 手で打つ名前は短く、アンダースコアを使わない(複数語はハイフン)
- 新規ソースの1行目に SPDX を書く。すべて `AGPL-3.0-or-later`
- Python は 3.11 以上、ruff(format+lint)、型ヒント、pytest
- コミットは小さく、日本語で「何を・なぜ」

## 作る範囲

- 注文は申込み(とメール)で止める。決済・エスクローは作らない(仕様)
- 在庫の正は店側。アプリ側は店側在庫APIの値を表示するだけで、在庫を持たない・減らさない
- 仕様書にない画面・エンドポイントは、作る前に理由を添えて提案する

## ライセンス

- コードはすべて AGPL-3.0-or-later。iPhone・iPad の App Store 配布だけ
  第7条の追加許可を付ける(リポジトリ直下の `APPSTORE.md`、`backend/LICENSING.md`)
- PR は CLA なしで受ける(inbound=outbound)
- 非公開の統合アプリ aiseed は作らない(2026-12-08)。MIT で切り出す部分も作らない
