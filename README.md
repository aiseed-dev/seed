# seed — Claude と一緒に種を播く

**写真を撮るだけで、植物の観察が記録になる。** 入力欄に打ち込みません。撮った写真を Claude が読み、あなたが一言話す。それがそのまま記録になります。何を、どう読むかは、手引き（Skill）が決めます。最初の手引きは自然農法です。

**手引きは場面ごとにあります。** 観察の形が違う物を、一次資料から書きました。どれも読み方の手引きで、育て方や手入れの指図は書きません。

| 手引き | 場面 | 見る物 |
|---|---|---|
| `farm` | 自然農法の畑、耕作放棄地 | 草から土を読み、播いて確かめる |
| `garden` | 庭と鉢、ベランダ | 同じ株の段階、葉と花、傷みの出方 |
| `tree` | 一本の木を一年 | 芽吹きから落葉まで、樹冠、幹と根元 |
| `woodland` | 里山と林 | 層ごとの姿、林床、稚樹、獣の痕、竹 |
| `walk` | 歩いて出会う花 | 花と葉と生えている所から、名の候補 |
| `waterside` | 水辺と田の畦 | 水位、水際からの植物の帯、外来の候補 |

選ぶ時は、アプリの「話す」で「ここは庭として見たい」と言います。命令なら `seed handbook use garden` です。自然農法のほかの五つは 2026-11-11 に書いた最初の版で、使って外れた所を直して育てます。自分の場面の手引きを書く手順は `skill-builder/06-新しい場面の手引き.md` にあります。

**最初の手引き: Claude と一緒に、耕作放棄地で自然農法をはじめる。** 畑で写真を撮り、Claude と話す。それが記録になる。記録をもとに、自分のアプリを作っていく。

▶ 動画（3 分）: https://www.youtube.com/watch?v=AkR-jltFTZg ・ Web: https://seed.aiseed.dev/ （紹介と、公開された記録。Claude の読み取りと話すは準備中）

- **記録を残す。** 撮った写真と話した事が、そのまま記録になります。記録は素の文字で、あなたの PC に残ります。畑は一回の確かめに一年かかります。季節が答えを返した時に見返せる物があるかどうかで、次の年が変わります。
- **アプリを作る。** 畑も人も一枚ずつ違うので、要るアプリは幾つもあります。天気予報、肥料の値段、草の名の同定、売るためのサイト。いいアプリがあれば使い、不便な所は直し、無ければ作る。「これからは収穫の量も記録して」「収穫の表の画面を作って」と話すと、Claude が手引きと画面を足します。

**一週間で分かった事（2026-11-08）。** 畑の知識は、地質から農地の手続きまで広い。画面を増やす代わりに、Claude が読む手引き（Skill）を育てたら、一週間で 11 組になった（畑を読む手引き 14 章、引く資料は 470 余り）。作業の安全、刈った物を燃やしてよいか、水路と土地改良区、漬物を売る時の法令。一週間で全部は出来ない。足りない手引きは、まだ幾らでもある。AI で仕事は無くならず、形が変わる。手引きを書き、Claude が読んだ物を畑で確かめるのが、ソフトウェアエンジニアの仕事になる。

<p align="center">
<img src="docs/images/app-talk.jpg" width="280" alt="話す: Claude の読み、問い、次の一枚">
<img src="docs/images/field-2026-11-02.jpg" width="280" alt="セイタカアワダチソウとオギに覆われた耕作放棄地">
</p>

![撮る → 話す → 記録 → 公開](docs/images/flow.svg)

## 使ってみる

アプリは [Flet](https://flet.dev/)（Python だけで PC、Web、スマートフォンに同じコードで出る）で作っています。Python 3.11 以上が要ります。

### 命令を打たずに開く

このページの緑の「Code」から「Download ZIP」で取り、解いたフォルダーの中の一つを二度押しします。

- Windows: `open-seed.bat`
- macOS: `open-seed.command`
- Linux: `open-seed.sh`

初めての時は、要る部品を入れてからアプリが開きます（数分かかります）。二度目からはすぐ開きます。Claude Code が入っていない時やログインしていない時は、最初に「準備」の画面が出て、ボタンで入れられます。

確かめたのは Linux です。Windows と macOS でうまく開かない時は、下の命令で入れてください。

### 命令で入れる

```bash
git clone https://github.com/aiseed-dev/seed.git
```

```bash
cd seed
```

```bash
python -m venv .venv && .venv/bin/pip install -e ".[app]"
```

```bash
.venv/bin/flet run
```

アプリの画面が開きます。写真を送ると Claude が読みます。記録は `~/seed/` に出来ます。Windows では `.venv\Scripts\` の下の物を使います。

PC に Claude Code が入っていてログインしていれば（Claude の契約は Pro 以上）、鍵は要りません。手元に畑の写真が無ければ、`sample/` の三枚（作者の畑。撮った場所の座標がそのまま入っていて、この土地の資料も引けます）を左下のボタンで選んでください。

フォークして自分の物にしてください。直した物は戻せます。いいアプリが出来たら PyPI に上げます（例: 同じ作者の [fieldnotes-farm](https://pypi.org/project/fieldnotes-farm/)）。

### スマートフォンで試す

USB で繋いだ Android に入れて動かします。PC に Flutter と Android Studio、スマートフォンに USB デバッグの許可が要ります。

```bash
.venv/bin/flet devices
```

```bash
.venv/bin/flet debug android --device-id <ID> --arch arm64-v8a
```

ターミナルに「Flutter run key commands」と出たら、スマートフォンに画面が出ています。Python を直したら `R`、終わるときは `q`。

アプリにするには `.venv/bin/flet build apk --arch arm64-v8a`。出来た `build/apk/seed-farm.apk` を入れます。iPhone は Mac で作ります（[docs/iPhone 版.md](docs/iPhone%20版.md)）。

## 画面

- **話す**: 写真を送ると、Claude が今日の一枚を大きく出し、見つけた事を言い、一つ問い返し、次に撮るとよい物を言います。写真ごとに、植物の名と状態のタグが付きます。頼み事は下の一行に言葉で書きます。PC では手元の Claude Code が受けます。スマートフォンでは、自分の Claude の鍵か、招待コードでサーバーを通します。
- **写真**: 月ごと、日ごとに見渡し、タグで絞り、大きく開いて「この草の名前は？」「今日の一枚にする」「この写真を外す」ができます。
- **この土地**: 座標から引いた、この土地の成り立ち（地形、土、水と災害の区域、歴史）と、昔の地図と空中写真。最初のプラグインです。同じ形のプラグインに **天気**（二週間の予報と地温・土の水分）と **手続き**（貸し農園から農地法 3 条まで）があります。
- **撮る**: 左下のボタン。標準のカメラに近い形で、写真と動画を撮ります。PC では、写真・動画・zip をファイルから選べます。

<p align="center">
<img src="docs/images/app-photo.jpg" width="300" alt="写真を大きく開いた所">
<img src="docs/images/app-land.jpg" width="300" alt="この土地">
</p>

## プロジェクトフォルダー

`~/seed/` がプロジェクトフォルダーです。Claude Code の仕事場と同じ物です。

```
~/seed/
  CLAUDE.md              Claude Code を開いた時の決まり
  skill/                 手引き。言葉で足した事はここに入る
  plugins/               画面。一つの .py が一つの画面
  fields/北の畑/          畑ごとの記録
    observations/        観察。読みの行と、あなたの言葉
    photos/              写真（座標入り）
    videos/              動画と、撮った時と場所の .json
    place.md plan.md     土地の資料、栽培計画
    public/              公開した物の控え
```

座標は記録から外しません。人に見える所に出るのは、あなたが下書きを読んで「出す」と言った行と写真だけです（写真は位置の情報を外した物。下書きでは Claude が人の名前を「近所の方」のような言い方に直します）。サーバーに届いた物は、サーバーの人が読んでから載ります。

スマートフォンの記録は PC に送れます。

1. PC で、プロジェクトフォルダーの中で `seed home` を打ちます（6 桁の招待コードが出ます。PC とスマートフォンは同じ Wi-Fi に）。
2. スマートフォンの seed で、上の端の歯車を押し、「PC を探す」を押します。
3. 「招待コード」の欄に、PC に出ている 6 桁を打って「保存」を押します。
4. 撮ると、写真が PC のプロジェクトフォルダーに入り、PC の Claude Code が読み、答えがスマートフォンに戻ります。動画は、カメラを出た時に PC の `videos/` に送られます。PC に残るのが本物で、スマートフォンには縮めた写しだけが残ります。

## 機能は自分で足す

- **言葉で足す。** 「これからは収穫の量も記録して」と話すと、Claude が `skill/` の手引きに書き足します。
- **画面を足す。** 「収穫の表の画面を作って」「水をやった日を一覧にして」と話すと、Claude が `plugins/収穫.py` や `plugins/水やり.py` を書きます。ファイルは `TITLE`、`ICON`、`build(app)` の三つを持つだけです。見本は `src/seed/plugins/land.py`。
- **芯を変える。** 撮る、位置、話すと写真の画面そのものを変えるなら、フォークして自分の Claude Code に頼みます。
- **部品を足す。** アプリに要る部品が Flet に無ければ、Flet の拡張として作り、[flet-tools](https://github.com/aiseed-dev/flet-tools) に置いて PyPI に出します。印刷（flet-printing）と GPU の地図（flet-gpumap）はそうして出来ました。天気のグラフで困った「SVG の字を描かない」は、字も描く SVG の部品の提案として flet-tools に置いてあります。seed の中で回り道をするより、部品にして Flet を使う人みんなの物にします。

足す時の手順は、Claude Code が読む手引き [skill-builder/](skill-builder/SKILL.md) にあります。畑を読む手引きは [skill/](skill/SKILL.md)、家の PC を仲間のために動かして守る手引きは [skill-keeper/](skill-keeper/SKILL.md)、プロジェクトフォルダーの形を見直して整える手引きは [skill-folder/](skill-folder/SKILL.md)、鍵と口と機械を表と突き合わせる道具 kagi の手引きは [skill-kagi/](skill-kagi/SKILL.md) です。

詳しい使い方は [docs/利用マニュアル.md](docs/利用マニュアル.md) にあります。

## 作者の畑で

11 月 2 日、徳島の元田んぼ。背丈を超えるセイタカアワダチソウと、白い穂の草が一面を覆い、作物はカボチャが一株だけでした。写真を撮り、草を刈り、記録に「土は固い」「棒が入るのは 20cm ぐらい」と書きました。

24 枚の写真を Claude に渡すと、写っている物を書いた行が 17 行戻りました。Claude は白い穂を「ススキらしい」と読み、作者は「オギ」と言いました。土の固さは写真には写らない、と Claude 自身が書いています。地形（氾濫平野）と土壌図（水田化褐色低地土）は、座標から公開の地図を引いた物です。固い層の厚さはまだ分かりません。次に見る事として、計画に残っています。

## 作っている場所と期間

徳島の吉野川沿い、[藍のふるさと](https://japan-heritage.bunka.go.jp/ja/stories/story081/)から。Built with Claude: Japan 2026（2026-11-02 から 11-08）の間に書いています。

seed は、同じ作者の三つ目です。

- [aiai](https://github.com/aiseed-dev/aiai)（Zenn のハッカソン）: ふだん使っている AI に手引きを読ませ、AI とのチャットの履歴を使う。
- [fieldnotes](https://github.com/aiseed-dev/fieldnotes)（Meta のハッカソン）: 畑で写真を撮り、Meta の Muse で読む。2026-11-11 に seed に一本化した（履歴は seed の中に。読みは Claude に、写真の覆い％と声の書き取りは Meta のまま。古い記録は `seed import fieldnotes` で移る）。
- seed: 写真を撮って Claude と話し、記録を残し、アプリを作っていく。

作る時は、作者が言葉で決め、Claude（Fable）が形と確かめをし、別の Claude（Opus、Sonnet）が書きました。

- [docs/初めての人へ.md](docs/初めての人へ.md) — 何から触り、どの順に読むか
- [docs/基本計画.md](docs/基本計画.md) — 何を、なぜ
- [docs/設計書.md](docs/設計書.md) — どういう形で
- [docs/利用マニュアル.md](docs/利用マニュアル.md) — 使い方
- [docs/記録の形.md](docs/記録の形.md) — 記録のファイルの中身
- [docs/運用マニュアル.md](docs/運用マニュアル.md) — サーバーを置いた後に、毎日・毎週・毎月する事

Discord「AI と一緒に自給農」: https://discord.gg/Q8pwMH2uTA

ライセンス: AGPL-3.0-or-later（[LICENSE](LICENSE)）。iPhone と iPad の App Store（TestFlight を含みます）で配る時だけ、追加の許可があります（[APPSTORE.md](APPSTORE.md)）。貢献も、AGPL-3.0-or-later とこの追加の許可のもとで受けます（CLA は要りません）。
