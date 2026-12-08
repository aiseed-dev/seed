# CLAUDE.md — admin(Flet・AGPL-3.0-or-later)

共通の決まりはリポジトリ直下の CLAUDE.md。
仕様は `docs/reps/admin-v1/docs/07_admin.md`。DB 直結で、運営者だけが使う。

## 規約

- backend の models / services を import して使う(`boot.py` が `../backend` を
  sys.path に足す)。同じ処理を admin 側に書き直さない。スキーマの正は `backend/db/schema.sql`
- 各 view が自分でデータ取得と状態を持つ(自己完結型)
- 実行は `flet run --web`(運営者のローカル、または SSH トンネル)
- 画面を作る・変えるときは `.claude/skills/design` を読む

## admin で守ること

- 公開 API(`/admin/*`)は作らない。DB 直結が仕様で、攻撃面を増やさないため
