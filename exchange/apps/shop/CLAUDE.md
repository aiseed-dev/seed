# CLAUDE.md — shop(販売用アプリ・Flutter・AGPL-3.0-or-later)

共通の決まりはリポジトリ直下の CLAUDE.md。

- 仕様: `docs/reps/shop-v1/docs/05_shop.md`
- API: `docs/reps/backend-v1/docs/03_api_spec.md`
- デザイン: `docs/reps/seed-v1/docs/10_design.md`。画面を作る・変えるときは `.claude/skills/design` を読む
- App Store 配布の追加許可: `APPSTORE.md`(リポジトリ直下)

使ってよいパッケージは go_router、file_selector(取込ファイル選択)、core(`packages/core`)と、
必要になったときの http, image_picker, cached_network_image, intl, mobile_scanner(QR)。これ以外を足すときは理由を添えて先に確認する。

## Widget の作り方

情報提供・コミュニティ向けのアプリなので、状態管理ライブラリ(Riverpod・provider・bloc)
は使わず、小さな自己完結型 Widget で組む。

- 各画面・部品は StatefulWidget が自分でデータ取得(core の API クライアント)と状態を持つ。
  親から渡すのは ID とコールバックだけ
- Widget 間の連携はコンストラクタ引数とコールバック
- グローバル状態は core の Session シングルトン1つ(認証トークン等)
- 状態は 読込中(null)/ エラー(リトライ。API 不応答は「メンテナンス中」)/ データ の3つ。
  await の後は mounted を確かめる
- 1ファイル1Widget、1Widget 200行以内を目安
- ルーティングは go_router(Web のディープリンク・QR の飛び先)
- UI テキストは日本語、Material 3。色は core の定数から取る
- 画面はこのアプリの中に置き、core には置かない(アプリ独立の原則)
