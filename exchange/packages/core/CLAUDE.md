# CLAUDE.md — core(Dart 共有パッケージ・AGPL-3.0-or-later)

共通の決まりはリポジトリ直下の CLAUDE.md。
API の正は `docs/reps/backend-v1/docs/03_api_spec.md`。

## 役割

配管だけを置く: api_client / models / session / constants(docs/10 の配色)/
共通 Widget(ListingCard・TypeBadge・DesignText など最小限)。
画面・ナビゲーション・go_router の設定は各アプリに置く(アプリ独立の原則)。
seed・shop のどちらか専用のコードも各アプリに置く。

## 規約

- パッケージ名は core(publish しない。各アプリから path で参照)
- 状態管理ライブラリは持ち込まない。Session はシングルトン1つ
- 依存は http、intl だけ。足すときは理由を添えて先に確認する
- 共通 Widget を足す・変えるときは `.claude/skills/design` を読む
