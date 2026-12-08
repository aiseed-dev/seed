# CLAUDE.md — backend(FastAPI・AGPL-3.0-or-later)

共通の決まりはリポジトリ直下の CLAUDE.md。

## 読む順

1. `README.md`
2. `docs/reps/backend-v1/docs/01_requirements.md`
3. 作業に関係する仕様(`03_api_spec.md`、`08_implementation_plan.md` など)

`db/schema.sql` と SQLAlchemy モデルがずれたら schema.sql が正。

## 構成

- `app/main.py`: ルーターの登録(API の一覧はここの `include_router`)
- `app/core/`: 設定・DB・PocketBase トークン検証・エラー
- `app/models/` `app/schemas/` `app/routers/` `app/services/`
- `db/schema.sql`、`deploy/`(Caddy・systemd・nftables・バックアップ)、`scripts/`、`tests/`

## Python 規約

- FastAPI / SQLAlchemy 2.0(`Mapped[]`)/ Pydantic v2
- 型ヒントを付け、`Any` は使わない
- テストは pytest + httpx.AsyncClient。ルーターごとに正常系・認可・バリデーションを最低限
- DB アクセスは必要ならサービス層へ。リポジトリパターン等の抽象化は入れない
- メールは `services/mail.py` に集める(localhost の Stalwart へ SMTP。環境変数で外部リレーに切替)
- 帳票は openpyxl で xlsx を直接作る。QR は segno
- 画像はローカルディスク(`/srv/seed/images/`、開発時 `./data/images/`)に置き、DB にはパスだけ
- 認証は PocketBase トークンを Bearer で受け、ミドルウェアで検証する(03_api_spec)。閲覧系は認証なし

## 進め方

テストが通ってからコミットする。SPDX は `python scripts/spdxcheck.py` で検査する。

## backend で守ること

- 登録品種チェックを緩めない・飛ばさない(種苗法対応がこのアプリの要)
- PocketBase には身元だけを置き、業務データは PostgreSQL に置く
- `/admin/*` `/staff/*` の公開 API は作らない。運営管理は admin/ が DB 直結で行う(攻撃面を増やさない)
