# 植物の資料の下敷き — 作物と草の型

作者が前のプロジェクト aiseed で作った、植物一種ごとの資料の型です（aiseed の `data/data-collection/doc/crop-template-v0.1.md` と
`weed-template-v0.1.md`、2026-02-04 の版）。`plants/` に新しい植物を足す時に、何を集めるかの並びとして使います。

## 使い方

- 型は、集める項目の並びです。中身は資料から埋め、行ごとに `sources.md` か `sources-world.md` の番号（A1、W1 …）を付けます。
  資料の無い項目は空のまま残します（型の決まりと同じく `""` か `[]`）。Claude が知っている事で埋めません
- aiseed では、この型を AI に渡して中身を作らせていました。seed ではそうしません。植物の資料は、読んだ資料と、
  本人が畑で見た事から書くからです（`README.md` の決まり）
- JSON のまま持つ事はしません。項目は、植物のディレクトリーの `README.md` の見出しにします。
  `image_urls` に当たる物は `photos/` と `figures/` に置き、その `README.md` の一覧に載せます
- 草の型の `life_cycle_stages`（芽、ロゼット、伸びる、花、実と種、枯れて分かれる）は、一枚の写真で名を当てるより、
  芽から枯れるまでを日を越えて並べて見るための物です。同じ草を季節の順に撮った本人の写真が、この欄の中身になります
- ある畑での意味（「この畑では」）は、ここではなく、その人の手引きの 06 章の「本人が書く所」に書きます（`README.md`）

## 作物の型（種全体。品種ではない）

```
{
  "name_jp": "標準和名（例：トマト）",
  "name_kana": "ヨミガナ",
  "scientific_name": "学名",
  "family_jp": "科名",
  "common_names": {
    "en": ["英語名"],
    "jp": ["別名"]
  },
  "type": "種別（作物, 緑肥, 兼用）", // ★分類のためのタグ

  "history_and_origin": {
    "place_of_origin": "原産地（例：南米アンデス山脈）",
    "history_of_domestication": "栽培化の歴史の要約",
    "spread_and_adaptation_history": [ // ★ "introduction_to_japan" から変更
    {
      "region": "東アジア（日本、中国、朝鮮半島など）",
      "period": "伝来したおおよその時期（例：16世紀）",
      "route_and_process": "伝播の経緯や、その地域でどのように受容・土着化していったかの要約"
    },
    {
      "region": "ヨーロッパ（特に地中海沿岸）",
      "period": "伝来したおおよその時期（例：16世紀）",
      "route_and_process": "当初は観賞用だったが、後に食用として広まった経緯など"
    }
    // ... 他の重要な地域に関する情報を追加可能 ...
    ]
  },
  
  "botanical_characteristics": {
    "summary": "種としての植物学的特徴の要約",
    "growth_habit": "生育習性（つる性, 直立性, etc.）",
    "root_system": "根系の特徴（直根性, 浅根性, 窒素固定能力の有無など）",
    "flower_and_pollination": "花と受粉様式（自家受粉, 虫媒花など）",
    "life_cycle": "生活環（一年草, 多年草など）"
  },

  "role_in_regenerative_agriculture": {
    "summary": "リジェネラティブ農業における、この種の全体的な役割と価値",
    "soil_improvement_effects": ["窒素固定", "硬盤破砕", "有機物供給", "リン酸可溶化"],
    "biodiversity_contribution": ["益虫の誘引（バンカープランツ）", "蜜源・花粉源"],
    "allelopathy_info": "アレロパシー（他の植物への影響）に関する情報",
    "cover_crop_potential": "被覆作物（カバークロップ）としての適性評価（被覆速度, 越冬性など）"
  },
  
  // ★★★ このセクションが品種群設定の参考となる ★★★
  "cultivar_diversity_info": {
    "summary": "この種が持つ多様性の概要（例：果実の色、形、大きさ、早晩性など、多様な品種が存在する）",
    "classification_axes": [ // ★品種を分類するための「軸」を列挙
      {
        "axis_name": "果実のサイズによる分類",
        "groups": ["大玉系", "中玉系", "ミニトマト系"]
      },
      {
        "axis_name": "草型による分類",
        "groups": ["芯止まり性（ブッシュ型）", "非芯止まり性（つる性）"]
      },
      {
        "axis_name": "利用目的による分類",
        "groups": ["生食用品種", "加工用品種"]
      },
      {
        "axis_name": "熟期による分類",
        "groups": ["早生", "中生", "晩生"]
      }
    ],
    "breeding_history_summary": "主要な育種の歴史や方向性（例：病害虫抵抗性、収量性、食味向上など）",
    "traditional_and_heirloom_varieties": "代表的な固定種や伝統品種に関する情報"
  },

  "basic_cultivation_info": {
    "climate_preference": "好む気候条件（冷涼, 温暖など）",
    "soil_preference": "好む土壌条件（pH, 排水性など）",
    "sowing_season": "播種の代表的な時期",
    "harvesting_season": "収穫の代表的な時期",
    "major_pests_and_diseases": "この種に共通して見られる主要な病害虫"
  },

  "references": ["参考にした情報源のURLや書籍名"]
}
```

## 草の型（一生の姿を追う）

```
{
  "name_jp": "標準和名",
  "name_kana": "ヨミガナ",
  "scientific_name": "学名",
  "family_jp": "科名",
  "common_names": {
    "en": ["英語名"],
    "jp": ["地方名", "別名"]
  },
  "summary": {
    "one_line_description": "この植物を一行で表すキャッチコピー（例：春を告げる小さな地面の絨毯）",
    "overall_description": "植物の一生を通した全体的な特徴と、畑での役割についての要約（150-250文字）"
  },
  
  "history_and_origin": {
    "place_of_origin": "原産地",
    "classification": "分類（在来種, 史前帰化植物, 帰化植物, etc.）", // ★雑草・野草ならではの分類
    "background": "この植物が持つ歴史的背景の要約（例：元々は薬草として栽培されていた、など）",
    "spread_and_adaptation_history": [
      {
        "region": "東アジア（日本、中国、朝鮮半島など）",
        "period": "侵入・伝来したおおよその時期",
        "route_and_process": "どのように広がり、現在の生態的地位を築いたかの経緯（例：牧草に混入、土木工事に伴い拡散など）"
      }
    ]
  },

  "life_cycle_stages": [
    {
      "stage_name": "発芽・双葉",
      "months": [3, 4, 9],
      "description": "このステージでの姿、形、特徴。",
      "image_urls": ["URL of a photo of this stage"],
      "identification_points": "このステージでの見分け方のポイント、類似種との違い。",
      "ecological_role": "このステージでの生態系での役割（例：他の植物の発芽を抑制する）"
    },
    {
      "stage_name": "ロゼット期・本葉の展開",
      "months": [4, 5, 10, 11, 12, 1, 2],
      "description": "地面に張り付くように葉を広げる。越冬時の姿。",
      "image_urls": ["URL of a photo of this stage"],
      "identification_points": "葉の形や切れ込みが同定の鍵。",
      "ecological_role": "地面を覆い、土壌の乾燥や侵食を防ぐ。"
    },
    {
      "stage_name": "茎の伸長・成長期",
      "months": [], "description": "", "image_urls": [], "identification_points": "", "ecological_role": ""
    },
    {
      "stage_name": "開花期",
      "months": [], "description": "", "image_urls": [], "identification_points": "", "ecological_role": ""
    },
    {
      "stage_name": "結実・種子形成期",
      "months": [], "description": "", "image_urls": [], "identification_points": "", "ecological_role": ""
    },
    {
      "stage_name": "枯死・分解期",
      "months": [11, 12, 1],
      "description": "地上部は枯れるが、立ったままの枯れ姿が生き物の隠れ家になる。",
      "image_urls": ["URL of a photo of this stage"],
      "identification_points": "枯れた後の姿も同定の手がかりになることがある。",
      "ecological_role": "枯れた根が土に残り、土壌の物理性を改善する。"
    }
  ],

  "overall_properties": {
    "indicator_summary": "この植物の存在が、一生を通じて土壌や環境について何を教えてくれるかの要約。",
    "soil_preference": {
      "ph": "好むpH（弱酸性, 中性, etc.）",
      "nutrient_level": "好む栄養レベル（富栄養, 貧栄養, etc.）",
      "physical_condition": "好む土壌の物理性（硬い土, 柔らかい土, etc.）"
    },
    "coexistence_strategy": {
      "summary": "この植物と畑で共存していくための全体的な考え方。",
      "benefits": ["益虫を呼ぶ", "コンパニオンプランツとなる"],
      "management_tips": "関わる（刈るなど）のに最適なタイミングは、〇〇期。目的は△△。"
    },
    "utilization": {
      "edible_info": "食用としての利用法と注意点。",
      "medicinal_info": "薬用としての利用法と注意点。",
      "other_uses": "緑肥、マルチ材としての利用法。"
    }
  },

  "references": ["参考にした情報源のURLや書籍名"]
}
```
