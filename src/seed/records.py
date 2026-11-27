# SPDX-License-Identifier: AGPL-3.0-or-later
"""記録の読み書き。仕様は docs/記録の形.md で、コードはそれに合わせる。

一行の文法は fieldnotes（11-11 に seed に一本化。古い記録は importfn.py で移す）の docs/records.md と同じ。
ここにあるのは、行（Line）、一回の観察（Observation）、栽培計画（Plan）、判定の付いた行（Mark）、
公開ファイル（Public）、本人のフォルダー（Folder）の読み書きだけ。ネットも AI も呼ばない。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import math
import os
import re
import secrets
import stat
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import yaml

log = logging.getLogger(__name__)
# ---------------------------------------------------------------- 行

# docs/記録の形.md §2 の正規表現そのまま
LINE_RE = re.compile(
    r"^- (?P<key>[a-z][a-z0-9_]*): (?P<text>.*?)"
    r"(?:\s+→ farmer: (?P<verdict>right|wrong)(?: \((?P<reason>.*)\))?)?$"
)
# Line.parse は LINE_RE と同じ読みを、二乗にならない手順でする（LINE_RE のまま読むと、空白の長い並びや
# 「→ farmer: wrong (」の繰り返しで、位置ごとに行の終わりまで読み直す）
_HEAD_RE = re.compile(r"- (?P<key>[a-z][a-z0-9_]*): ")
_VERDICT_RE = re.compile(r"(?<!\s)\s++→ farmer: (?P<verdict>right|wrong)")  # 空白の並びの頭からだけ
# 空白の並びの頭からだけ始める（並びの途中の位置ごとに空白を読み直して二乗にならない）
CONFIDENCE_RE = re.compile(r"(?<!\s)\s*\[(?P<c>\d(?:\.\d{1,2})?)\]$")
KEY_RE = re.compile(r"^[a-z][a-z0-9_]*\Z")
VERDICTS = ("right", "wrong")
EMPTY = "(none)"

# 判定の行は書かない（§3）。見つけたら uncertain に落とす。日本語と英語の形
DIRECTIVE_RE = re.compile(
    r"(べき|しなさい|なさい|してください|して下さい|しましょう|せよ|必要があります"
    r"|\b(?:you )?(?:should|must|need to|have to|ought to)\b)",
    re.IGNORECASE,
)

# 読みのキーと順（§3）
READING_KEYS = (
    "overall",
    "soil_surface",
    "plants",
    "dominant",  # 優占する草 2〜4 種、多い順に（fieldnotes から、11-11）
    "crops",
    "emerging",  # 播いた・植えた物の芽生え
    "tags",  # 写真一枚に一行。「<写真の名>: <植物の名>, <状態>, …」（手引き 06「写真のタグ」）
    "zone",  # 畑の中でほかと違う所。同じ key が何行あってもよい
    "water",
    "acidity",  # 草から読んだ酸度、肥え方、乾き（三つの目安）
    "fertility",
    "dryness",
    "access",  # 道、通える距離。候補地で特に
    "sun_slope",  # 日当たり、傾斜
    "surroundings",  # 周りの畑、獣の痕
    "change",  # 同じ場所の前の観察からの変化。前の観察が渡されたときだけ
    "basis",
    "uncertain",
    "next_to_observe",
)
# 写真のタグの状態の語（tags の行。手引き 06「写真のタグ」）。植物の名は自由
TAG_STATES = {
    "ja": ("発芽", "育ち", "開花", "結実", "枯れ", "刈った", "播いた", "植えた", "収穫", "裸地"),
    "en": (
        "sprouting",
        "growing",
        "flowering",
        "fruiting",
        "withered",
        "cut",
        "sown",
        "planted",
        "harvested",
        "bare",
    ),
}
RECORD_KEYS = ("did", "saw", "said", "note", "ask")  # ask は本人が知りたいこと（自由な言葉）
# 本人が知りたいこと（前書きの ask）。典型の物を選べる。語は英語のまま、表示と依頼の文は ASK_WORDS
ASKS = ("grow", "soil", "plants", "history", "access", "sow", "next", "names")
ASK_WORDS = {
    "ja": {
        "grow": "この土地で何が育つか",
        "soil": "土と地質と水はけ",
        "plants": "草から今の土を読む",
        "history": "この土地の歴史と地名の由来",
        "access": "借りられるか、買えるか、手続き",
        "sow": "今の時期に何を播くか",
        "next": "売る、加工の候補",
        "names": "写真に写っている植物の名前",
    },
    "en": {
        "grow": "What can grow on this land",
        "soil": "Soil, geology and drainage",
        "plants": "What the weeds say about the soil now",
        "history": "The history of this land and the origin of its place names",
        "access": "Whether it can be rented or bought, and the paperwork",
        "sow": "What to sow in this season",
        "next": "What could be sold or processed",
        "names": "The names of the plants in the photos",
    },
}


def ask_word(key: str, language: str) -> str:
    """ask の語を本人の言語で。無い言語は en。知らない key はそのまま。"""
    return ASK_WORDS.get(language, {}).get(key) or ASK_WORDS["en"].get(key) or key


def parse_asks(text: str | None) -> list[str]:
    """ "grow,soil" のような文字列を ask の列に。知らない語は ValueError。"""
    out: list[str] = []
    for w in (text or "").replace(";", ",").split(","):
        w = w.strip()
        if not w:
            continue
        if w not in ASKS:
            raise ValueError(f"ask は {ASKS}: {w!r}")
        if w not in out:
            out.append(w)
    return out


# 栽培計画 plan.md の ## Plan のキーと順（記録の形 §10）。mix は混植
PLAN_KEYS = (
    "cut",
    "ground",
    "sow",
    "host",
    "mix",
    "cover",
    "no_input",
    "basis",
    "uncertain",
    "next_to_observe",
)
PLAN_RECORD_KEYS = ("decided", "did")
H_PLAN = "Plan"
# 本人の言葉の key（観察と栽培計画の ## Record）。この key の行は、終わりの [数] と → farmer: を文として読む
PERSON_KEYS = frozenset(RECORD_KEYS + PLAN_RECORD_KEYS)

# str.splitlines が行を切る字の全部（\r\n は二字とも替わる）。一行に書く値は、これを空白に替える
_BREAKS = str.maketrans(dict.fromkeys("\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029", " "))


def fold(text: str) -> str:
    """一行に書く字から、行を切る字を空白に替える（空白の並びは縮めない。読み戻した文が同じになるため）。"""
    return text.translate(_BREAKS)


@dataclass
class Line:
    """一行。confidence が付いていれば AI の行、無ければ本人の行。"""

    key: str
    text: str
    confidence: float | None = None
    verdict: str | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        # 文と理由の改行は空白に畳む（書いた後に読み戻すと、改行の後ろが別の行や見出しになる。検-047）。
        # 断らないのは、外の答えから行を作る所が多く、答え一つで落ちる様になるため
        if isinstance(self.text, str):
            self.text = fold(self.text)
        if isinstance(self.reason, str):
            self.reason = fold(self.reason)
        # 判定の無い行の文の中の「→ farmer:」は、書いて読み戻すと本人の判定になるので、prompts.clean_text と同じに替える。
        # 判定の付いた行（Line.parse が判定を切り分けた行、道具で付けた行）と、本人の key の行（後ろを全部文として
        # 読むので振りにならない）は変えない。prompts は records を import するので、同じ一行をここに書く
        if self.verdict is None and self.key not in PERSON_KEYS and isinstance(self.text, str):
            self.text = self.text.replace("→ farmer:", "→ farmer;")
        if not KEY_RE.match(self.key):
            raise ValueError(f"key は [a-z][a-z0-9_]*: {self.key!r}")
        if self.confidence is not None and not 0.0 <= self.confidence <= 1.0:
            raise ValueError(f"confidence は 0〜1: {self.confidence!r}")
        if self.verdict is not None and self.verdict not in VERDICTS:
            raise ValueError(f"verdict は right か wrong: {self.verdict!r}")

    @property
    def by_ai(self) -> bool:
        return self.confidence is not None

    @property
    def judged(self) -> bool:
        return self.verdict is not None

    @property
    def directive(self) -> bool:
        """判定の行（「刈るべき」の形）か。"""
        return bool(DIRECTIVE_RE.search(self.text))

    @classmethod
    def parse(cls, s: str) -> Line | None:
        """一行を読む。行の形でなければ None。

        本人の言葉の key（PERSON_KEYS）の行は、「- key: 」の後ろを全部文として読む（本人の行に確からしさと判定は
        付かない。文の終わりの [0.90] や → farmer: を、書いて読み戻した時に AI の行や判定に変えないため。検-052）。
        ほかの行の終わりの [数] は、0〜1 の中の時だけ確からしさ。外の数（[5]）は文の一部。
        """
        got = _split_line(s.rstrip("\n"))
        if not got:
            return None
        key, text, verdict, reason = got
        if key in PERSON_KEYS:
            h = _HEAD_RE.match(s.rstrip("\n"))
            return cls(key, s.rstrip("\n")[h.end() :])
        conf = None
        cm = CONFIDENCE_RE.search(text)
        if cm and float(cm["c"]) <= 1.0:
            conf = float(cm["c"])
            text = text[: cm.start()]
        return cls(key, text, conf, verdict, reason)

    def render(self) -> str:
        s = f"- {self.key}: {self.text}"
        if self.confidence is not None:
            s += f" [{self.confidence:.2f}]"
        if self.verdict:
            s += f"  → farmer: {self.verdict}"
            if self.reason:
                s += f" ({self.reason})"
        return s

    def marked(self, verdict: str, reason: str | None = None) -> Line:
        return Line(self.key, self.text, self.confidence, verdict, reason)

    def same_statement(self, other: Line) -> bool:
        """key と text が同じか。判定を引き継ぐ条件。"""
        return self.key == other.key and self.text == other.text


def _split_line(s: str) -> tuple[str, str, str | None, str | None] | None:
    """LINE_RE.match と同じ (key, text, verdict, reason)。形でなければ None。

    text は一番短い物（LINE_RE の .*?）: 前から順に「→ farmer: 判定」を見て、その後が行の終わりか
    「 (理由)」で行が終わる物の最初で切る。text と理由は改行を含まない（LINE_RE の . と同じ）。
    """
    s = s.removesuffix("\n")  # LINE_RE の $ は終わりの改行一つの前でも当たる
    h = _HEAD_RE.match(s)
    if not h:
        return None
    rest = s[h.end() :]  # 切り出すので、rest の頭の空白の並びも頭から見える（後ろ読みに ": " が掛からない）
    first_nl, last_nl = rest.find("\n"), rest.rfind("\n")
    for m in _VERDICT_RE.finditer(rest):
        if 0 <= first_nl < m.start():  # text に改行が入る。後の物も同じ
            return None
        e = m.end()
        if e == len(rest):
            return h["key"], rest[: m.start()], m["verdict"], None
        if rest.startswith(" (", e) and rest.endswith(")") and len(rest) >= e + 3 and last_nl < e + 2:
            return h["key"], rest[: m.start()], m["verdict"], rest[e + 2 : -1]
    if first_nl >= 0:
        return None
    return h["key"], rest, None, None


def parse_lines(block: str) -> list[Line]:
    """見出しの下の文から行だけを取る。行の形でない文と (なし) は読み飛ばす。"""
    out = []
    for raw in block.splitlines():
        line = Line.parse(raw)
        if line:
            out.append(line)
    return out


def render_lines(lines: list[Line]) -> str:
    return "\n".join(l.render() for l in lines) if lines else EMPTY


def split_block(block: str) -> tuple[list[Line], str]:
    """見出しの下の文を (行, 行の形でない文) に分ける。行でない文は元の順のまま、(none) と前後の空行は除く。"""
    lines: list[Line] = []
    rest: list[str] = []
    for raw in block.splitlines():
        line = Line.parse(raw)
        if line:
            lines.append(line)
        elif raw.strip() != EMPTY:
            rest.append(raw)
    while rest and not rest[0].strip():
        rest.pop(0)
    while rest and not rest[-1].strip():
        rest.pop()
    return lines, "\n".join(rest)


def join_text(a: str, b: str) -> str:
    """残す文を二つ、空行一つを挟んで繋ぐ。片方が空ならもう片方。"""
    return f"{a}\n\n{b}" if a and b else a or b


def render_section(heading: str, lines: list[Line], text: str = "") -> str:
    """見出し一つ。行の後に、本人が書き足した行でない文をそのまま置く。どちらも無ければ (none)。"""
    if not text:
        body = render_lines(lines)
    elif lines:
        body = f"{render_lines(lines)}\n\n{text}"  # 空行を挟まないと Markdown では最後の行の続きになる
    else:
        body = text
    return f"## {heading}\n{body}\n"


def render_kept_sections(sections: list[tuple[str, str]]) -> list[str]:
    """知らない見出しを、題と中身をそのまま。"""
    return [f"## {title}\n{block}\n" if block else f"## {title}\n" for title, block in sections]


def demote_directives(lines: list[Line]) -> list[Line]:
    """判定の形の文を uncertain に落とす（設計書 §10）。本人の行には触らない。"""
    out = []
    for l in lines:
        if l.by_ai and l.directive and l.key != "uncertain":
            out.append(
                Line(
                    "uncertain",
                    f"（読みでなく判定の形だった: {l.key}）{l.text}",
                    l.confidence,
                    l.verdict,
                    l.reason,
                )
            )
        else:
            out.append(l)
    return out


def sort_reading(lines: list[Line], keys: tuple[str, ...] = READING_KEYS) -> list[Line]:
    """手引きの key の順に並べる（同じ key は元の順）。知らない key は後ろ。"""
    rank = {k: i for i, k in enumerate(keys)}
    return sorted(lines, key=lambda l: rank.get(l.key, len(keys)))


# ---------------------------------------------------------------- 前書きと見出し

FRONT_RE = re.compile(r"\A---\n(?P<front>.*?)\n---\n?(?P<body>.*)\Z", re.DOTALL)
# 題は一字目か、空白でない字で終わる所でだけ切る（空白の並びの途中の位置ごとに、並びの終わりまで読み直さない）。
# 当たる所と題は .+? の形と同じ
HEADING_RE = re.compile(r"^## (?P<title>.(?:.*?\S)??)\s*$", re.MULTILINE)
MODEL_IN_HEADING_RE = re.compile(r"^(?P<name>.+?) \((?P<arg>[^()]+)\)$")


def _plain(v):
    """YAML の日付や入れ子を文字と素の型に。日付は 'YYYY-MM-DD' の文字で持つ。"""
    if isinstance(v, (dt.date, dt.datetime)):
        return (
            v.isoformat()
            if isinstance(v, dt.date) and not isinstance(v, dt.datetime)
            else v.isoformat(sep=" ")
        )
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    return v


# 前書きの大きさの上限（UTF-8 の bytes）。sample/ と tests/ の中で一番大きい前書きは、テストで読む
# handbooks/walk/SKILL.md の 2456 bytes（観察の前書きは sample/ の 272 bytes）。その 10 倍より上の切りの良い値
FRONT_MAX = 32 * 1024
# 前書きの入れ子の深さの上限（鍵と値の組と列の段の数。上の段の組を 1 段と数える）。
# 深い入れ子は読む所（再帰）と書き戻す所（safe_dump）で RecursionError になるので、読む時に断る
FRONT_DEPTH = 32


class _FrontLoader(yaml.SafeLoader):
    """前書きを読む。錨（&a）と別名（*a）は断る。別名を重ねると小さい文が読んだ後に大きく膨らむため。"""

    depth = 0

    def compose_node(self, parent, index):
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
            raise yaml.composer.ComposerError(
                None, None, "前書きに錨と別名（&、*）は使えない", event.start_mark
            )
        if not isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
            return super().compose_node(parent, index)
        if self.depth >= FRONT_DEPTH:  # 入れ子の段は、鍵と値の組と列の数で数える
            raise yaml.composer.ComposerError(
                None, None, f"前書きの入れ子は {FRONT_DEPTH} 段まで", event.start_mark
            )
        self.depth += 1
        try:
            return super().compose_node(parent, index)
        finally:
            self.depth -= 1


def load_front(text: str):
    """外から来た前書きの YAML を読む。大きすぎる物、錨・別名の在る物、入れ子の深すぎる物は yaml.YAMLError。"""
    if len(text.encode("utf-8")) > FRONT_MAX:
        raise yaml.YAMLError(f"前書きは {FRONT_MAX} bytes まで")
    try:
        return yaml.load(text, Loader=_FrontLoader)  # SafeLoader を継いだ物
    except RecursionError as e:  # 深さの上限より前に、ほかの形の再帰で尽きた時の備え
        raise yaml.YAMLError("前書きの入れ子が深すぎる") from e


def split_front(text: str) -> tuple[dict, str]:
    m = FRONT_RE.match(text)
    if not m:
        return {}, text
    front = load_front(m["front"]) or {}
    if not isinstance(front, dict):
        raise TypeError("前書きは鍵と値の組")
    return _plain(front), m["body"]


class _FrontDumper(yaml.SafeDumper):
    """前書きを書く。同じ物が二度出ても錨と別名（&、*）で書かない（読む側の _FrontLoader が断るため）。"""

    def ignore_aliases(self, data) -> bool:
        return True


def render_front(front: dict) -> str:
    """前書き。上の段は一行に一つの鍵（流れる形にしない）、中の列だけ [a, b] の形。

    読む時と同じ上限（FRONT_MAX、FRONT_DEPTH）を越える物は、書かずに ValueError（読めなくなるファイルを作らない）。
    """

    def dump(flow: bool | None) -> str:
        return yaml.dump(
            front, Dumper=_FrontDumper, allow_unicode=True, sort_keys=False, default_flow_style=flow
        ).rstrip("\n")

    try:
        text = dump(None)
        if text.startswith("{"):  # 鍵が全部単純な値だと一行に畳まれるので、段の形で書き直す
            text = dump(False)
        load_front(text)  # 読む側と同じ確かめ（大きさ、深さ）
    except (yaml.YAMLError, RecursionError) as e:
        raise ValueError(f"前書きを書けない（{FRONT_MAX} bytes、入れ子 {FRONT_DEPTH} 段まで）") from e
    return "---\n" + text + "\n---\n"


def split_sections(body: str) -> list[tuple[str, str]]:
    """'## 見出し' ごとに (見出し, 下の文) に分ける。最初の見出しより前の文は捨てる。"""
    out = []
    matches = list(HEADING_RE.finditer(body))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        out.append((m["title"], body[m.end() : end].strip("\n")))
    return out


def preface(body: str) -> str:
    """最初の見出しより前の文（前書きと最初の見出しの間に本人が書いた物）。前後の空行は除く。"""
    m = HEADING_RE.search(body)
    return (body[: m.start()] if m else body).strip("\n")


def model_heading(name: str, model: object) -> str:
    """'Reading (claude-opus-5-5)' の形の見出しの題。モデルの名は前書きや外から来るので、一行に畳む（検-047）。"""
    return f"{name} ({fold(str(model or 'none'))})"


def heading_arg(title: str) -> tuple[str, str | None]:
    """'読み (claude-opus-5-5)' → ('読み', 'claude-opus-5-5')。"""
    m = MODEL_IN_HEADING_RE.match(title)
    return (m["name"], m["arg"]) if m else (title, None)


# ---------------------------------------------------------------- 一回の観察

# 見出しは英語のまま（国際対応）。表示は seed.lang が訳す
H_READING = "Reading"
H_EARLIER = "Earlier reading"
H_DATA = "Data"
H_RECORD = "Record"
NEXT_HEADINGS = ("Sell", "Process", "Host or teach", "Paperwork")
MODEL_CLAUDE_CODE = "claude-code"
KINDS = ("own", "candidate")  # 自分の畑か、候補地（自分の畑でない場所）か
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
OBSERVATION_FRONT_KEYS = (
    "date",
    "time",
    "photos",
    "location",
    "lookup",
    "model",
    "language",
    "kind",
    "ask",
    "coverage",
    "cover_range",
    "cover_model",
)
H_CHECKS = "Checks"
CHECK_KEY_RE = re.compile(r"^h\d+\Z")
CHECK_RESULTS = ("agrees", "disagrees", "cannot tell")
TIME_RE = re.compile(r"^\d{2}:\d{2}:\d{2}\Z")
CONTROL_RE = re.compile("[\x00-\x1f\x7f\u2028\u2029]")  # 道に入れない制御の字と、行と段落を分ける字
DRIVE_RE = re.compile(r"^[A-Za-z]:")  # Windows の C: で始まる道（C:\… も C:a.jpg も）


def _time_text(v: object) -> str:
    """前書きの time を 'HH:MM:SS' の字に。引用符の無い 10:00:00 は、YAML が 60 進の数（36000）として読むので戻す。

    YAML が 60 進の数にするのは頭が 1〜9 の時だけ（00:10:00 は字のまま）なので、H:MM:SS（1〜23 時）から来た数は
    3600 以上。HH:MM（二つ組、10:00 → 600）から来た数は 1439 以下なので戻さず、前と同じ誤りにする（違う時刻に読まない）。
    """
    if isinstance(v, int) and not isinstance(v, bool) and 3600 <= v < 24 * 3600:
        return f"{v // 3600:02d}:{v // 60 % 60:02d}:{v % 60:02d}"
    return str(v)


def photo_path_ok(rel: object) -> bool:
    """観察の photos の一つが、フォルダーの中を指す相対の道か。

    絶対の道（/…、C:…、\\…）、/ で分けた部分に .. の在る道、\\ を含む道は断る。. だけの部分と空の部分
    （a//b、終わりの /）は通す（フォルダーの外を指さず、繋ぐ所で同じ道に解ける）。フォルダー / 道 で開くので、絶対の道だと
    フォルダーが無視され、.. だと外へ出る。photos/<日>/<名> のほか observations/<id>.sam/<n>.jpg も通す。
    """
    if not isinstance(rel, str):  # 前書きは外から来る。字でない物（3、null）は、後で道を繋ぐ所で落ちる
        return False
    s = rel
    return (
        bool(s)
        and not CONTROL_RE.search(s)  # 改行で、Claude への依頼の文に見出しや行を足させない（検-051）
        and not s.startswith("/")
        and not DRIVE_RE.match(s)
        and "\\" not in s
        and ".." not in s.split("/")  # 部分が .. そのものの時だけ。IMG..jpg の様な名は通す
    )


def coord_ok(c: object) -> bool:
    """[緯度, 経度] が int か float（bool は除く）の二つで、有限、緯度 ±90、経度 ±180 の中か。

    字の数（"33.9"）は通さない。後の計算の所で落ちるため。
    """
    if not isinstance(c, (list, tuple)) or len(c) != 2:
        return False
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in c):
        return False
    lat, lon = float(c[0]), float(c[1])
    return math.isfinite(lat) and math.isfinite(lon) and abs(lat) <= 90 and abs(lon) <= 180


def write_atomic(path: Path, text: str) -> None:
    """記録のファイルを、隣の一時のファイルに書いてから置き換える（途中で止まっても元のファイルが切れずに残る）。

    settings.write_secret と同じ形: 一時のファイルの名は書くたびに違い、O_EXCL で新しく作る（先に置かれた物や
    symlink を辿らない）。誤りの時は一時のファイルを消す。許可は、元のファイルが在ればその物、無ければ今まで通り
    （umask に従う）。改行は \\n のまま（Windows でも）。錠は無い。

    path が symlink の時は、リンクを解いた先の本物のファイルに書き（一時のファイルもその隣）、リンクは残す（本人が
    記録を別の盤に置いて繋いでいる形のため）。指す先の無いリンクは、指す先に作る（前の write_text と同じ）。
    """
    path = Path(path)
    if path.is_symlink():
        path = Path(os.path.realpath(path))
    data = text.encode("utf-8")  # 書けない字はここで落ちる（元のファイルに触る前）
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        mode = None
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def one_line(text: object) -> str:
    """本人の文を一行に（改行で行や見出しを足させない）。空白の並びは一つにする。"""
    return " ".join(str(text or "").split())


class JudgedLines:
    """AI の行（reading）に本人の判定を付け、置き換えても判定を残す。観察と栽培計画で同じ。

    使う側は reading, earlier, record, model を持ち、KEYS（行の順）と RECORD_KEYS（本人の行の key）を決める。
    """

    KEYS: tuple[str, ...] = READING_KEYS
    RECORD_KEYS: tuple[str, ...] = RECORD_KEYS
    H_LINES: str = H_READING  # AI の行の見出しと、その前の読みの見出し
    H_LINES_EARLIER: str = H_EARLIER
    reading: list[Line]
    earlier: list[Line]
    record: list[Line]
    model: str | None
    # 本人がファイルに手で書き足した物。読みには使わず、書き戻すときに元の場所の近くにそのまま残す
    kept_front: dict  # 前書きの知らない鍵
    kept_text: dict[str, str]  # 知っている見出し → その下の行の形でない文
    kept_sections: list[tuple[str, str]]  # 知らない見出し (題, 中身)、元の順
    kept_preface: str  # 前書きと最初の見出しの間の文

    def reread(self, new_reading: list[Line], model: str) -> None:
        """もう一度読ませた結果を入れる。AI の行は置き換え、判定と本人の行は残す。

        key と text が同じ行には前の判定を引き継ぐ。判定が付いていたのに消えた（文が変わった）行は
        「前の読み」に移す。判定の形の文は uncertain に落とす。
        """
        new_reading = sort_reading(demote_directives(new_reading), self.KEYS)
        carried: list[Line] = []
        for n in new_reading:
            old = next((o for o in self.reading if o.same_statement(n)), None)
            carried.append(n if not (old and old.judged) else n.marked(old.verdict, old.reason))
        gone = [o for o in self.reading if o.judged and not any(o.same_statement(n) for n in new_reading)]
        self.earlier = self.earlier + gone
        self.reading = carried
        self.model = model
        # 読みの下に本人が書いた文は置き換える前の読みについての言葉なので、判定の付いた古い行と同じく前の読みへ移す
        moved = self.kept_text.pop(self.H_LINES, "")
        if moved:
            self.kept_text[self.H_LINES_EARLIER] = join_text(
                self.kept_text.get(self.H_LINES_EARLIER, ""), moved
            )

    def mark(self, key: str, verdict: str, reason: str | None = None, text: str | None = None) -> Line:
        """読みの行に本人の判定を付ける。同じ key が複数なら text で選ぶ。

        text は全文か、その行だけに含まれる一部（長い行を全部打たなくてよい）。
        """
        same_key = [l for l in self.reading if l.key == key]
        hits = [l for l in same_key if text is None or l.text == text]
        if not hits and text:
            hits = [l for l in same_key if text in l.text]
        if not hits:
            raise KeyError(f"読みに無い行: {key!r}")
        if len(hits) > 1:
            raise KeyError(f"{key!r} の行が {len(hits)} つある。text で選ぶ")
        i = self.reading.index(hits[0])
        self.reading[i] = hits[0].marked(verdict, reason)
        return self.reading[i]

    def say(self, key: str, text: str) -> Line:
        """本人の行を足す。"""
        if key not in self.RECORD_KEYS:
            raise ValueError(f"本人の行の key は {self.RECORD_KEYS}: {key!r}")
        line = Line(key, text)
        self.record.append(line)
        return line

    def unjudged(self) -> list[Line]:
        return [l for l in self.reading if not l.judged]


@dataclass
class Observation(JudgedLines):
    """observations/<date>-<time>.md 一つ。"""

    date: str
    time: str
    photos: list[str] = field(default_factory=list)
    location: dict | None = None  # {center: [lat, lon], points: n, extent_m: m}
    lookup: str | None = None
    model: str | None = None
    language: str = "en"
    kind: str = "own"
    ask: list[str] = field(default_factory=list)  # 本人が知りたいこと（ASKS の語）
    coverage: dict[str, float] = field(default_factory=dict)  # SAM の覆い％（名詞 → ％）
    cover_range: dict[str, list[float]] = field(default_factory=dict)  # 写真が二枚以上の時の [低, 高]
    cover_model: str | None = None
    reading: list[Line] = field(default_factory=list)
    earlier: list[Line] = field(default_factory=list)
    checks: list[Line] = field(default_factory=list)  # ## Checks。仮説に写真が何を言うか（§21）
    checks_model: str | None = None
    data: list[Line] = field(default_factory=list)
    record: list[Line] = field(default_factory=list)
    kept_front: dict = field(default_factory=dict)
    kept_text: dict[str, str] = field(default_factory=dict)
    kept_sections: list[tuple[str, str]] = field(default_factory=list)
    kept_preface: str = ""

    def __post_init__(self) -> None:
        if not DATE_RE.match(self.date):
            raise ValueError(f"date は YYYY-MM-DD: {self.date!r}")
        if not TIME_RE.match(self.time):
            raise ValueError(f"time は HH:MM:SS: {self.time!r}")
        if self.kind not in KINDS:
            raise ValueError(f"kind は {KINDS}: {self.kind!r}")
        bad = [a for a in self.ask if a not in ASKS]
        if bad:
            raise ValueError(f"ask は {ASKS}: {bad!r}")
        bad = [p for p in self.photos if not photo_path_ok(p)]
        if bad:
            raise ValueError(f"photos はフォルダーの中の相対の道（.. と \\ と絶対の道は使えない）: {bad!r}")
        center = self.location.get("center") if isinstance(self.location, dict) else None
        if center is not None and not coord_ok(center):
            raise ValueError(f"location の center は有限の [緯度, 経度]（±90、±180）: {center!r}")

    @property
    def filename(self) -> str:
        return f"{self.date}-{self.time.replace(':', '')}.md"

    # --- 読み書き
    @classmethod
    def parse(cls, text: str) -> Observation:
        front, body = split_front(text)
        obs = cls(
            date=str(front.get("date", "")),  # 引用符の無い日付は split_front が 'YYYY-MM-DD' の字にする
            time=_time_text(front.get("time", "")),
            photos=list(front.get("photos") or []),
            location=front.get("location"),
            lookup=str(front["lookup"]) if front.get("lookup") else None,
            model=front.get("model"),
            language=str(front.get("language") or "en"),
            kind=str(front.get("kind") or "own"),
            ask=[str(a) for a in (front.get("ask") or [])],
            coverage={str(k): float(v) for k, v in (front.get("coverage") or {}).items()},
            cover_range={str(k): [float(x) for x in v] for k, v in (front.get("cover_range") or {}).items()},
            cover_model=front.get("cover_model"),
            kept_front={k: v for k, v in front.items() if k not in OBSERVATION_FRONT_KEYS},
        )
        obs.kept_preface = preface(body)
        # 同じ見出しが二つあれば行を一つにまとめる（後の物だけ読むと前の行が書き戻しで消え、前だけ読むと後の判定が使われない）
        for title, block in split_sections(body):
            name, arg = heading_arg(title)
            lines, text = split_block(block)
            if name == H_READING:
                obs.reading = obs.reading + lines
                if arg and arg != "none" and not obs.model:  # (none) は読みがまだ無い印
                    obs.model = arg
            elif name == H_EARLIER:
                obs.earlier = obs.earlier + lines
            elif name == H_CHECKS:
                obs.checks = obs.checks + lines
                if arg and arg != "none" and not obs.checks_model:
                    obs.checks_model = arg
            elif name == H_DATA:
                obs.data = obs.data + lines
            elif name == H_RECORD:
                obs.record = obs.record + lines
            else:  # 知らない見出しは読みには使わず（読む側は壊れない）、書き戻すときに残す
                obs.kept_sections.append((title, block))
                continue
            if text:
                obs.kept_text[name] = join_text(obs.kept_text.get(name, ""), text)
        return obs

    def front(self) -> dict:
        f: dict = {"date": self.date, "time": self.time, "photos": list(self.photos)}
        if self.location:
            f["location"] = self.location
        if self.lookup:
            f["lookup"] = self.lookup
        if self.model:
            f["model"] = self.model
        f["language"] = self.language
        if self.kind != "own":
            f["kind"] = self.kind
        if self.ask:
            f["ask"] = list(self.ask)
        if self.coverage:
            f["coverage"] = dict(self.coverage)
        if self.cover_range:
            f["cover_range"] = {k: list(v) for k, v in self.cover_range.items()}
        if self.cover_model:
            f["cover_model"] = self.cover_model
        f.update(self.kept_front)
        return f

    def render(self) -> str:
        t = self.kept_text
        parts = [render_front(self.front())]
        if self.kept_preface:
            parts.append(f"{self.kept_preface}\n")
        parts.append(render_section(model_heading(H_READING, self.model), self.reading, t.get(H_READING, "")))
        if self.earlier or t.get(H_EARLIER):
            parts.append(render_section(H_EARLIER, self.earlier, t.get(H_EARLIER, "")))
        if self.checks or t.get(H_CHECKS):
            heading = model_heading(H_CHECKS, self.checks_model)
            parts.append(render_section(heading, self.checks, t.get(H_CHECKS, "")))
        parts.append(render_section(H_DATA, self.data, t.get(H_DATA, "")))
        parts.append(render_section(H_RECORD, self.record, t.get(H_RECORD, "")))
        parts += render_kept_sections(self.kept_sections)
        return "\n".join(parts)

    @classmethod
    def read(cls, path: Path) -> Observation:
        return cls.parse(Path(path).read_text(encoding="utf-8"))

    def write(self, path: Path) -> None:
        write_atomic(path, self.render())

    # --- 操作

    def mark(self, key: str, verdict: str, reason: str | None = None, text: str | None = None) -> Line:
        """読みの行か、仮説の確かめの行（h<n>）に本人の判定を付ける。"""
        if not CHECK_KEY_RE.match(key):
            return super().mark(key, verdict, reason, text)
        hits = [l for l in self.checks if l.key == key and (text is None or text in l.text)]
        if not hits:
            raise KeyError(f"確かめに無い行: {key!r}")
        if len(hits) > 1:
            raise KeyError(f"{key!r} の行が {len(hits)} つある。text で選ぶ")
        i = self.checks.index(hits[0])
        self.checks[i] = hits[0].marked(verdict, reason)
        return self.checks[i]

    def recheck(self, new_checks: list[Line], model: str) -> None:
        """確かめ直した結果を入れる。同じ文の判定は引き継ぎ、判定の付いた消えた行は前の読みに移す。"""
        carried = []
        for n in new_checks:
            old = next((o for o in self.checks if o.same_statement(n)), None)
            carried.append(n if not (old and old.judged) else n.marked(old.verdict, old.reason))
        gone = [o for o in self.checks if o.judged and not any(o.same_statement(n) for n in new_checks)]
        self.earlier = self.earlier + gone
        self.checks = carried
        self.checks_model = model


# ---------------------------------------------------------------- 栽培計画 plan.md（記録の形 §10）

H_PLAN_EARLIER = "Earlier plan"
PLAN_FRONT_KEYS = ("since", "season", "language", "model")


@dataclass
class Plan(JudgedLines):
    """plan.md 一つ。借りる・買うことができた畑の栽培計画。AI の行は仮説で、決めるのは本人（decided）。"""

    KEYS = PLAN_KEYS
    RECORD_KEYS = PLAN_RECORD_KEYS
    H_LINES = H_PLAN
    H_LINES_EARLIER = H_PLAN_EARLIER

    since: str
    season: str = ""
    language: str = "en"
    model: str | None = None
    reading: list[Line] = field(default_factory=list)  # ## Plan
    earlier: list[Line] = field(default_factory=list)
    data: list[Line] = field(default_factory=list)
    record: list[Line] = field(default_factory=list)
    kept_front: dict = field(default_factory=dict)
    kept_text: dict[str, str] = field(default_factory=dict)
    kept_sections: list[tuple[str, str]] = field(default_factory=list)
    kept_preface: str = ""

    def __post_init__(self) -> None:
        if not DATE_RE.match(self.since):
            raise ValueError(f"since は YYYY-MM-DD: {self.since!r}")

    @classmethod
    def parse(cls, text: str) -> Plan:
        front, body = split_front(text)
        plan = cls(
            since=str(front.get("since", "")),
            season=str(front.get("season") or ""),
            language=str(front.get("language") or "en"),
            model=front.get("model"),
            kept_front={k: v for k, v in front.items() if k not in PLAN_FRONT_KEYS},
        )
        plan.kept_preface = preface(body)
        # 同じ見出しが二つあれば行を一つにまとめる（後の物だけ読むと前の行が書き戻しで消え、前だけ読むと後の判定が使われない）
        for title, block in split_sections(body):
            name, arg = heading_arg(title)
            lines, text = split_block(block)
            if name == H_PLAN:
                plan.reading = plan.reading + lines
                if arg and arg != "none" and not plan.model:  # (none) は計画がまだ無い印
                    plan.model = arg
            elif name == H_PLAN_EARLIER:
                plan.earlier = plan.earlier + lines
            elif name == H_DATA:
                plan.data = plan.data + lines
            elif name == H_RECORD:
                plan.record = plan.record + lines
            else:  # 知らない見出しは読みには使わず、書き戻すときに残す
                plan.kept_sections.append((title, block))
                continue
            if text:
                plan.kept_text[name] = join_text(plan.kept_text.get(name, ""), text)
        return plan

    def front(self) -> dict:
        f: dict = {"since": self.since}
        if self.season:
            f["season"] = self.season
        f["language"] = self.language
        if self.model:
            f["model"] = self.model
        f.update(self.kept_front)
        return f

    def render(self) -> str:
        t = self.kept_text
        parts = [render_front(self.front())]
        if self.kept_preface:
            parts.append(f"{self.kept_preface}\n")
        parts.append(render_section(model_heading(H_PLAN, self.model), self.reading, t.get(H_PLAN, "")))
        if self.earlier or t.get(H_PLAN_EARLIER):
            parts.append(render_section(H_PLAN_EARLIER, self.earlier, t.get(H_PLAN_EARLIER, "")))
        parts.append(render_section(H_DATA, self.data, t.get(H_DATA, "")))
        parts.append(render_section(H_RECORD, self.record, t.get(H_RECORD, "")))
        parts += render_kept_sections(self.kept_sections)
        return "\n".join(parts)

    @classmethod
    def read(cls, path: Path) -> Plan:
        return cls.parse(Path(path).read_text(encoding="utf-8"))

    def write(self, path: Path) -> None:
        write_atomic(path, self.render())

    @classmethod
    def new(cls, language: str, season: str = "", today: str | None = None) -> Plan:
        return cls(since=today or dt.date.today().isoformat(), season=season, language=language)


# ---------------------------------------------------------------- 仮説 hypotheses.md（記録の形 §21）

H_HYPOTHESES = "Hypotheses"
H_EXPECT = "Expect"
HYPOTHESES_FRONT_KEYS = ("language", "model")


@dataclass
class Hypotheses:
    """hypotheses.md 一つ。土地についての仮説（h<n>）と、写真に何が見えれば確かめられるか（## Expect）。

    本人の合う／違うは仮説の行に付く（right は確かめられた、wrong は違った）。番号は詰めない。
    """

    language: str = "en"
    model: str | None = None  # ## Expect を書いたモデル
    lines: list[Line] = field(default_factory=list)
    expect: list[Line] = field(default_factory=list)
    record: list[Line] = field(default_factory=list)
    kept_front: dict = field(default_factory=dict)
    kept_text: dict[str, str] = field(default_factory=dict)
    kept_sections: list[tuple[str, str]] = field(default_factory=list)
    kept_preface: str = ""

    @classmethod
    def parse(cls, text: str) -> Hypotheses:
        front, body = split_front(text)
        h = cls(
            language=str(front.get("language") or "en"),
            model=front.get("model"),
            kept_front={k: v for k, v in front.items() if k not in HYPOTHESES_FRONT_KEYS},
        )
        h.kept_preface = preface(body)
        for title, block in split_sections(body):
            name, arg = heading_arg(title)
            lines, text = split_block(block)
            if name == H_HYPOTHESES:
                h.lines = h.lines + lines
            elif name == H_EXPECT:
                h.expect = h.expect + lines
                if arg and arg != "none" and not h.model:
                    h.model = arg
            elif name == H_RECORD:
                h.record = h.record + lines
            else:
                h.kept_sections.append((title, block))
                continue
            if text:
                h.kept_text[name] = join_text(h.kept_text.get(name, ""), text)
        return h

    def front(self) -> dict:
        f: dict = {"language": self.language}
        if self.model:
            f["model"] = self.model
        f.update(self.kept_front)
        return f

    def render(self) -> str:
        t = self.kept_text
        parts = [render_front(self.front())]
        if self.kept_preface:
            parts.append(f"{self.kept_preface}\n")
        parts.append(render_section(H_HYPOTHESES, self.lines, t.get(H_HYPOTHESES, "")))
        if self.expect or t.get(H_EXPECT):
            parts.append(
                render_section(model_heading(H_EXPECT, self.model), self.expect, t.get(H_EXPECT, ""))
            )
        if self.record or t.get(H_RECORD):
            parts.append(render_section(H_RECORD, self.record, t.get(H_RECORD, "")))
        parts += render_kept_sections(self.kept_sections)
        return "\n".join(parts)

    @classmethod
    def read(cls, path: Path) -> Hypotheses:
        path = Path(path)
        return cls.parse(path.read_text(encoding="utf-8")) if path.exists() else cls()

    def write(self, path: Path) -> None:
        write_atomic(path, self.render())

    def next_key(self) -> str:
        nums = [int(l.key[1:]) for l in self.lines if CHECK_KEY_RE.match(l.key)]
        return f"h{max(nums, default=0) + 1}"

    def add(self, text: str, confidence: float | None = None) -> Line:
        """仮説を一つ足す。本人や資料の物は確からしさ無し（出典は text の括弧に）、AI の物は確からしさ付き。"""
        line = Line(self.next_key(), text, confidence)
        self.lines.append(line)
        return line

    def mark(self, key: str, verdict: str, reason: str | None = None, text: str | None = None) -> Line:
        """仮説に本人の判定（right は確かめられた、wrong は違った）。text は seed mark と同じ形のため（使わない）。"""
        for i, l in enumerate(self.lines):
            if l.key == key:
                self.lines[i] = l.marked(verdict, reason)
                return self.lines[i]
        raise KeyError(f"仮説に無い: {key!r}")

    def mark_expect(self, key: str, verdict: str, reason: str | None = None) -> Line:
        """見込みに本人の判定。wrong の見込みは写真で確かめない（checks.to_check）。"""
        for i, l in enumerate(self.expect):
            if l.key == key:
                self.expect[i] = l.marked(verdict, reason)
                return self.expect[i]
        raise KeyError(f"見込みに無い: {key!r}")

    def say(self, key: str, text: str) -> Line:
        """本人の行（## Record の note）を足す。"""
        line = Line("note" if key not in RECORD_KEYS else key, text)
        self.record.append(line)
        return line

    def open(self) -> list[Line]:
        """まだ確かめられていない（本人が wrong を付けていない）仮説。"""
        return [l for l in self.lines if l.verdict != "wrong"]

    def set_expect(self, lines: list[Line], model: str) -> None:
        """seed が書く見込み（h<数> の行）を lines で置き換える。本人が ## Expect に書いたほかの行は、後ろにそのまま残す。"""
        mine = [l for l in self.expect if not CHECK_KEY_RE.match(l.key)]
        self.expect = [l for l in lines if CHECK_KEY_RE.match(l.key)] + mine
        self.model = model


# ---------------------------------------------------------------- 合う／違うの付いた行（seed marks）

MARK_SOURCES = ("observation", "plan")


@dataclass
class Mark:
    """本人の判定が付いた AI の行一つと、それがどこにあったか。seed marks が集める（設計書 §5.4b の検証の環）。

    when は観察なら '2026-11-02 15:34:02'、栽培計画なら 'plan'。earlier は Earlier reading / Earlier plan にあった行
    （読み直しで置き換わった、前の読み）。
    """

    when: str
    key: str
    text: str
    verdict: str
    reason: str | None
    source: str  # MARK_SOURCES
    earlier: bool = False
    confidence: float | None = None

    @property
    def name(self) -> str:
        """seed mark / say に渡す名。観察なら '2026-11-02-153402'、栽培計画なら 'plan'。"""
        if self.source == "plan":
            return "plan"
        return self.when.replace(" ", "-").replace(":", "")

    @classmethod
    def collect(cls, doc: JudgedLines, when: str, source: str) -> list[Mark]:
        """観察か栽培計画一つから、判定の付いた行を、今の読み → 前の読みの順に。"""
        out = []
        checks = getattr(doc, "checks", [])
        for earlier, lines in ((False, doc.reading + checks), (True, doc.earlier)):
            for l in lines:
                if l.judged:
                    out.append(cls(when, l.key, l.text, l.verdict, l.reason, source, earlier, l.confidence))
        return out


# ---------------------------------------------------------------- 公開ファイル

PUBLIC_KEYS = (
    "id",
    "place",
    "coord",
    "since",
    "what",
    "next",
    "name",
    "contact",
    "word",
    "photo",
    "language",
    "observations",
)
PUBLIC_REQUIRED = ("id", "place", "since", "name", "word")
# 記録の id。長さにも上限（名が長すぎるとファイルの名にできず、開く所が 500 になる。検-062）。今の id は 30 字に満たない
ID_MAX = 64
ID_RE = re.compile(rf"^[a-z0-9-]{{1,{ID_MAX}}}\Z")
WORD_MAX = 200
# 個人情報の形。公開ファイルの文にあれば止める
# メールの形は、名の頭の前に名の字が無い所からだけ始める（同じ字の長い並びで、始めの位置ごとに読み直して二乗にならない）
PERSONAL_RE = re.compile(r"(\d{2,4}-\d{2,4}-\d{3,4}|(?<![\w.+-])[\w.+-]+@[\w-]+\.[\w.]+|〒?\d{3}-\d{4})")
# 「<」と英字か / か ! の後に、どこかで「>」が在る文（タグの形）。一番前の「<英字」まで戻らずに進み、そこから次の「>」を
# 探す形にして、「<a」の長い並びで始めの位置ごとに終わりまで読み直さない（search で在るかを見る形。当たる文は前と同じ）
HTML_RE = re.compile(r"\A[^<]*+(?:<(?![a-zA-Z/!])[^<]*+)*+<[a-zA-Z/!][^>]*+>")

# 公開の写真（記録の形 §5）。日の見出しの下の `- photo: <公開の名>`。名は手元の道から一つに決まる:
# photos/2026-11-02/101500.jpg ↔ 2026-11-02_101500.jpg
PHOTO_KEY = "photo"
PUBLIC_PHOTO_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,95}\.jpg\Z")
PUBLIC_PHOTO_REL_RE = re.compile(r"^(?P<day>\d{4}-\d{2}-\d{2})_(?P<file>[0-9A-Za-z][0-9A-Za-z._-]*\.jpg)\Z")
PUBLIC_PHOTOS_PER_DAY = 3
PUBLIC_PHOTOS_MAX = 12
PUBLIC_PHOTO_SIDE = 1280  # 送る時と、サーバーが書き直す時の長い辺
PUBLIC_PHOTO_BYTES = 600 * 1024  # 一枚


def safe_photo_name(name: object) -> bool:
    """公開の写真の名か（英数字と ._-、終わりは .jpg。.. と / は無い）。"""
    return isinstance(name, str) and bool(PUBLIC_PHOTO_RE.match(name)) and ".." not in name


def public_photo_name(rel: str) -> str | None:
    """手元の写真の相対の道 → 公開の名。photos/<日>/<名>.jpg の形でなければ None。"""
    parts = str(rel).split("/")
    if len(parts) != 3 or parts[0] != "photos" or not DATE_RE.match(parts[1]):
        return None
    name = f"{parts[1]}_{parts[2]}"
    return name if safe_photo_name(name) and PUBLIC_PHOTO_REL_RE.match(name) else None


def photo_url(record_id: str, name: str) -> str:
    """公開された写真のサーバーの上の道（/photos/<id>/<名>）。ページの <img> とアプリの札が使う。"""
    return f"/photos/{record_id}/{name}"


def photo_rel(name: str) -> str | None:
    """公開の名 → 手元の写真の相対の道（public_photo_name の逆）。形が違えば None。"""
    m = PUBLIC_PHOTO_REL_RE.match(name) if safe_photo_name(name) else None
    return f"photos/{m['day']}/{m['file']}" if m else None


def _public_coord(v) -> list[float] | None:
    """公開の coord を読む。無限、NaN、範囲の外は ValueError。数の数（二つか）は check() が見る。"""
    if not v:
        return None
    coord = [float(c) for c in v]
    if not all(math.isfinite(c) for c in coord) or (len(coord) == 2 and not coord_ok(coord)):
        raise ValueError(f"coord は有限の数で、緯度 ±90、経度 ±180 の中: {v!r}")
    return coord


@dataclass
class Public:
    """public/<id>.md 一つ。本人が観察から選んだ行。"""

    id: str
    place: str
    since: str
    name: str
    word: str
    coord: list[float] | None = None
    what: list[str] = field(default_factory=list)
    next: list[str] = field(default_factory=list)
    contact: str | None = None
    photo: str | None = None
    language: str = "en"
    days: dict[str, list[Line]] = field(default_factory=dict)  # 観察の日 → 行

    @property
    def observations(self) -> int:
        return len(self.days)

    def photo_names(self) -> list[str]:
        """`photo` の行が指す写真の名（日の順、重なりは一つに）。"""
        names = [n for d in sorted(self.days) for n in self.day_parts(d)[0]]
        return list(dict.fromkeys(names))

    def day_parts(self, day: str) -> tuple[list[str], list[Line]]:
        """その日の (写真の名, 文の行)。写真は日の頭に大きく、文は行のまま見せる（ページとアプリで同じ決まり）。"""
        lines = self.days.get(day, [])
        shots = [l.text.strip() for l in lines if l.key == PHOTO_KEY and safe_photo_name(l.text.strip())]
        return list(dict.fromkeys(shots)), [l for l in lines if l.key != PHOTO_KEY]

    def cover(self) -> str | None:
        """一覧に小さく出す一枚: 写真のある一番新しい日の、最初の写真の名。無ければ None。"""
        for day in sorted(self.days, reverse=True):
            shots, _ = self.day_parts(day)
            if shots:
                return shots[0]
        return None

    def check(self) -> list[str]:
        """仕様に合わない所を文で返す。空なら通る。サーバーも同じ検査をする。"""
        bad = []
        if not ID_RE.match(self.id):
            bad.append(f"id は [a-z0-9-] の {ID_MAX} 字まで")
        if not DATE_RE.match(self.since):
            bad.append("since は YYYY-MM-DD")
        if not self.place.strip():
            bad.append("place が無い")
        if not self.name.strip():
            bad.append("name が無い")
        if not self.word.strip():
            bad.append("word が無い")
        if len(self.word) > WORD_MAX:
            bad.append(f"word は {WORD_MAX} 字まで")
        if self.coord is not None:
            if len(self.coord) != 2:
                bad.append("coord は [lat, lon]")
            elif not coord_ok(self.coord):
                bad.append("coord は有限の数で、緯度 ±90、経度 ±180 の中")
            elif any(round(c, 2) != c for c in self.coord):
                bad.append("coord は小数 2 桁まで")
        for d in self.days:
            if not DATE_RE.match(d):
                bad.append(f"本文の見出しは日: {d!r}")
            shots = [l for l in self.days[d] if l.key == PHOTO_KEY]
            for l in shots:
                if not safe_photo_name(l.text.strip()) or l.by_ai or l.judged:
                    bad.append(f"photo の行は写真の名（英数字と ._-、.jpg）だけ: {l.text[:60]!r}")
            if len(shots) > PUBLIC_PHOTOS_PER_DAY:
                bad.append(f"写真は一日 {PUBLIC_PHOTOS_PER_DAY} 枚まで: {d}")
        if len(self.photo_names()) > PUBLIC_PHOTOS_MAX:
            bad.append(f"写真は全部で {PUBLIC_PHOTOS_MAX} 枚まで")
        text = self.render()
        if HTML_RE.search(text):
            bad.append("HTML は書かない")
        # 電話と座標は、全角の数字と記号を NFKC で半角に揃えてから見る。座標は度・分・秒の書き方も（検-062）
        flat = unicodedata.normalize("NFKC", text)
        if PERSONAL_RE.search(flat):
            bad.append("電話、メール、郵便番号の形の文がある")
        if fine_coords(flat) or fine_coord_words(flat) or DMS_RE.search(flat):
            bad.append("細かい座標の形の文がある（座標は前書きの coord に、小数 2 桁まで）")
        return bad

    @classmethod
    def parse(cls, text: str) -> Public:
        front, body = split_front(text)
        unknown = set(front) - set(PUBLIC_KEYS)
        if unknown:
            raise ValueError(f"前書きに知らない鍵: {sorted(unknown)}")
        missing = [k for k in PUBLIC_REQUIRED if k not in front]
        if missing:
            raise ValueError(f"前書きに無い鍵: {missing}")
        pub = cls(
            id=str(front["id"]),
            place=str(front["place"]),
            since=str(front["since"]),
            name=str(front["name"]),
            word=str(front["word"]),
            coord=_public_coord(front.get("coord")),
            what=[str(x) for x in front.get("what") or []],
            next=[str(x) for x in front.get("next") or []],
            contact=front.get("contact"),
            photo=front.get("photo"),
            language=str(front.get("language") or "en"),
        )
        for title, block in split_sections(body):
            pub.days[title.strip()] = parse_lines(block)
        return pub

    def front(self, for_index: bool = False) -> dict:
        f: dict = {"id": self.id, "place": self.place}
        if self.coord is not None:
            f["coord"] = self.coord
        f.update(since=self.since, what=list(self.what), next=list(self.next), name=self.name)
        if self.contact and not for_index:
            f["contact"] = self.contact
        f["word"] = self.word
        if self.photo:
            f["photo"] = self.photo
        f["language"] = self.language
        f["observations"] = self.observations
        return f

    def render(self) -> str:
        parts = [render_front(self.front())]
        for day in sorted(self.days):
            parts.append(f"## {day}\n{render_lines(self.days[day])}\n")
        return "\n".join(parts)

    @classmethod
    def read(cls, path: Path) -> Public:
        return cls.parse(Path(path).read_text(encoding="utf-8"))

    def write(self, path: Path) -> None:
        write_atomic(path, self.render())

    def add(self, obs: Observation, lines: list[Line]) -> None:
        """観察から選んだ行を、その日の下に足す。"""
        self.days.setdefault(obs.date, []).extend(lines)


CONTEXT_MAX = 8000  # 読みに添える畑の物（fieldctx.py）の長さの上限


def clean_context(text: str) -> str:
    """サーバーが受ける畑の物: 細かい座標らしい物を落とし、長すぎれば切る。"""
    return FINE_COORD_RE.sub("", text[:CONTEXT_MAX]).strip()  # 形を通す前に切る（長い文で形が遅くならない）


def coarse_coord(center: list[float]) -> list[float]:
    """公開用に小数 2 桁（約 1 km）に丸める。"""
    return [round(float(center[0]), 2), round(float(center[1]), 2)]


# 小数 3 桁以上の緯度と経度の対（例 34.123 134.456、34.1234, 134.5678、34.1234、134.5678）。
# 間の空白は戻らない量の指定（\s*+、Python 3.11 から）。戻ると、長い空白で二乗に遅くなる
FINE_COORD_RE = re.compile(
    r"(?<![\d.])(?P<lat>[-+]?\d{1,2}\.\d{3,})\s*+[,，、/]?\s*+(?P<lon>[-+]?\d{1,3}\.\d{3,})(?![\d.])"
)


# 度・分・秒の書き方（北緯34度04分12.4秒、34°04'12.4"、34°04′12″、34º04'12.4"、34d04m12.4s、N 34 04 12.4）。
# 秒まで在れば約 30 m で、小数 3 桁より細かい。分に小数 2 桁以上の物（34度4.207分、34°4.207′）も約 20 m。
# 分までの物（34度04分、約 2 km）と、分の小数 1 桁（34度4.2分、約 200 m）は通す。NFKC で揃えた文に使う
# （″ は ′′ に、º は o に、全角の数字は半角になる）。量の指定は戻らない形（\s*+、\d++）。長い数字の並びで二乗に遅くならない
_DEG = r"(?:\s*+(?:度|°)|[od])"
_MIN = r"(?:\s*+(?:分|['′’])|m)"
_SEC = r"(?:\s*+(?:秒|[\"″”]|′′|''|’’)|s(?![A-Za-z]))"
DMS_RE = re.compile(
    rf"(?<!\d)\d{{1,3}}{_DEG}\s*+\d{{1,2}}{_MIN}\s*+\d{{1,2}}(?:\.\d++)?{_SEC}"
    rf"|(?<!\d)\d{{1,3}}{_DEG}\s*+\d{{1,2}}\.\d{{2,}}+{_MIN}"
    r"|(?<![A-Za-z])[NSEW]\s*+\d{1,3}\s++[0-5]?\d\s++[0-5]?\d(?:\.\d++)?(?![\d.])"
)

# 一つだけの小数 3 桁以上の数でも、座標の言葉がすぐ傍に在れば座標と読む（北緯34.07012度、緯度は34.07012で、
# N34.07012、34.07012N、lat 34.0701）。対の形（FINE_COORD_RE）と同じ 3 桁（約 100 m）。言葉の無い数（収量は
# 12.3456 kg、pH 6.123）は通す。N・S・E・W は大文字だけで、前後に英字が無い時だけ。傍は 12 字まで（戻りは字数で限る）
_COORD_WORD = (
    r"(?:緯度|経度|北緯|南緯|東経|西経|(?<![A-Za-z])(?i:latitude|longitude|lat|lon|lng)(?![A-Za-z]))"
)
_FINE_NUM = r"[-+]?\d{1,3}\.\d{3,}+"
FINE_ONE_RE = re.compile(
    rf"{_COORD_WORD}[^\d\n]{{0,12}}?(?<![\d.])(?P<a>{_FINE_NUM})(?![\d.])"
    rf"|(?<![A-Za-z])[NSEW]\s?(?P<b>{_FINE_NUM})(?![\d.])"
    rf"|(?<![\d.])(?P<c>{_FINE_NUM})(?![\d.])"
    rf"(?:\s?(?:度|°|o(?![A-Za-z])|[NSEW](?![A-Za-z]))|[^\d\n]{{0,12}}?{_COORD_WORD})"
)


def fine_coord_words(text: str) -> list[str]:
    """座標の言葉の傍の、小数 3 桁以上の数（±180 の中の物だけ）。NFKC で揃えた文に使う（検-062 の 9）。"""
    out = []
    for m in FINE_ONE_RE.finditer(text):
        if abs(float(m.group("a") or m.group("b") or m.group("c"))) <= 180:
            out.append(m.group(0))
    return out


def fine_coords(text: str) -> list[str]:
    """文の中の、小数 3 桁以上の緯度経度らしい対（緯度 ±90、経度 ±180 の中の物だけ）。公開に出さない（設計書 §5.2）。"""
    out = []
    for m in FINE_COORD_RE.finditer(text):
        if abs(float(m.group("lat"))) <= 90 and abs(float(m.group("lon"))) <= 180:
            out.append(m.group(0))
    return out


# ---------------------------------------------------------------- 繋がり

CONNECTION_RE = re.compile(r"^- (?P<date>\d{4}-\d{2}-\d{2}) (?P<src>\S+) → (?P<dst>\S+): (?P<word>.*)$")


@dataclass
class Connection:
    date: str
    src: str
    dst: str
    word: str

    def __post_init__(self) -> None:
        # 一行に書く値。改行が在ると、読み戻した時に偽の繋がりの行が出来る（検-047 と同じ）
        self.date, self.src = fold(str(self.date)), fold(str(self.src))
        self.dst, self.word = fold(str(self.dst)), fold(str(self.word))

    def render(self) -> str:
        return f"- {self.date} {self.src} → {self.dst}: {self.word}"

    @classmethod
    def parse(cls, s: str) -> Connection | None:
        m = CONNECTION_RE.match(s.rstrip("\n"))
        return cls(m["date"], m["src"], m["dst"], m["word"]) if m else None


# ---------------------------------------------------------------- 本人のフォルダー


def _distance_m(a: list[float], b: list[float]) -> float:
    """二点の距離（m）。近い所だけなので平面で足りる。"""
    lat = math.radians((a[0] + b[0]) / 2)
    dy = (a[0] - b[0]) * 111_320
    dx = (a[1] - b[1]) * 111_320 * math.cos(lat)
    return math.hypot(dx, dy)


# 照会で答えなかった元の行（lookup.not_reached）の文の頭。lookup はこの語から文を作り、place.md はこの語で見分ける
NOT_REACHED_HEADS = {"ja": "届かなかった: ", "en": "Not reached: "}


def not_reached(line: Line) -> bool:
    """照会で答えなかった元の「届かなかった」の行か（文の頭で見分ける）。"""
    return line.text.startswith(tuple(NOT_REACHED_HEADS.values()))


def _merge_data(have: list[Line], lines: list[Line]) -> tuple[list[Line], int]:
    """place.md の ## Data に照会の行を足す。(新しい行の並び, 足した数)。

    同じ (key, 文) の行は足さない。「届かなかった」の行だけは、その key の今の様子を一行で持つ:
    届いた行を足す時は、同じ key の「届かなかった」の行を消す。「届かなかった」の行は、同じ key の届いた行が在れば
    足さず、同じ key の「届かなかった」の行が在れば、その位置で新しい物に置き換える。ほかの行（確認日の違う普通の行）は
    今まで通り積もる。
    """
    out = list(have)
    added = 0
    for l in lines:
        if any(x.key == l.key and x.text == l.text for x in out):
            continue
        if not_reached(l):
            if any(x.key == l.key and not not_reached(x) for x in out):
                continue
            old = [i for i, x in enumerate(out) if x.key == l.key and not_reached(x)]
            if old:
                out[old[0]] = l
                out = [x for i, x in enumerate(out) if i not in old[1:]]
            else:
                out.append(l)
        else:
            out = [x for x in out if not (x.key == l.key and not_reached(x))]
            out.append(l)
        added += 1
    return out, added


def _center(obs: Observation) -> list[float] | None:
    """観察の location の center。無い、形が違う時は None（その観察は距離で選ばない）。"""
    loc = obs.location
    return loc.get("center") if isinstance(loc, dict) else None


def _read_or_skip(path: Path) -> Observation | None:
    """観察を一つ読む。読めなければ一行知らせて None（一つ読めないだけで、一覧の命令を全部落とさない。検-052）。

    知らせるのはファイルの名と誤りの型と短い理由だけ（中身の行は出さない。前書きの誤りの文は行を写すので使わない）。
    """
    try:
        return Observation.read(path)
    except (ValueError, TypeError, yaml.YAMLError, OSError) as e:  # UnicodeDecodeError は ValueError
        why = "前書きの YAML を読めない" if isinstance(e, yaml.YAMLError) else _short_reason(e)
        log.warning("観察を読めないので飛ばす: %s（%s: %s）", Path(path).name, type(e).__name__, why)
        return None


def _short_reason(e: Exception) -> str:
    """誤りの理由を短く。この module の誤りの文は「何は何: 値」の形なので、値（ファイルから来た字）の前まで。"""
    if isinstance(e, (UnicodeDecodeError, OSError)):
        return "読めない"
    return (str(e).splitlines() or [""])[0].split(": ")[0][:80]


SENT_NAME = ".sent.json"  # 送った下書きの覚え（public/ の中。点で始まるので public/*.md の索引に入らない）


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class Folder:
    """~/seed/。道を決めるだけで、作る・読む・書くは呼ぶ側が選ぶ。"""

    root: Path
    bulk: Path | None = (
        None  # 重い物（originals/）を置く別の盤。無ければ root の中（keep.py、seed.toml の bulk）
    )
    project: Path | None = None  # fields/<名>/ の畑の時、プロジェクトの根（設計書 §5.12）。それ以外は None
    whole: bool = False  # 畑が幾つもあるプロジェクトの全体（root は根）。根そのものの観察は持たない

    def __post_init__(self) -> None:
        self.root = Path(self.root).expanduser()
        if self.bulk is not None:
            self.bulk = Path(self.bulk).expanduser()
        if self.project is not None:
            self.project = Path(self.project).expanduser()

    def shared(self, name: str) -> Path:
        """共有の物（skill、plugins、CLAUDE.md）の道。畑に在ればそれ、無ければプロジェクトの根の物。"""
        own = self.root / name
        if self.project is None or own.exists():
            return own
        return self.project / name

    @property
    def photos(self) -> Path:
        return self.root / "photos"

    @property
    def observations(self) -> Path:
        return self.root / "observations"

    @property
    def originals(self) -> Path:
        """写真の元（HEIC など）。keep が research のときだけ写す（keep.py）。bulk があればそちらの盤に。"""
        return (self.bulk or self.root) / "originals"

    def raw_dir(self, obs: Observation) -> Path:
        """読みの生の出力の置き場 observations/<id>.raw/。keep が research のときだけ書く。"""
        return self.observations / (Path(obs.filename).stem + ".raw")

    @property
    def place(self) -> Path:
        return self.root / "place.md"

    @property
    def next(self) -> Path:
        return self.root / "next.md"

    @property
    def plan(self) -> Path:
        """栽培計画（記録の形 §10）。借りる・買うことができた後に書く。"""
        return self.root / "plan.md"

    @property
    def hypotheses(self) -> Path:
        """土地の仮説と、写真に何が見えれば確かめられるか（記録の形 §21）。"""
        return self.root / "hypotheses.md"

    @property
    def concepts(self) -> Path:
        """写真の覆い％を測る名詞（SAM 3.1。記録の形 §22）。"""
        return self.root / "concepts.md"

    @property
    def plants(self) -> Path:
        """優占した草がなぜ優占するかの AI の読み plants/<Genus_species>.md（記録の形 §22）。"""
        return self.root / "plants"

    def sam_dir(self, obs: Observation) -> Path:
        """SAM 3.1 が見つけた物を写真に重ねた絵 observations/<id>.sam/。"""
        return self.observations / (Path(obs.filename).stem + ".sam")

    @property
    def public(self) -> Path:
        return self.root / "public"

    @property
    def sent_path(self) -> Path:
        """送った下書きの覚え public/.sent.json（{id: {"sha256", "at"}}）。手元だけの物で、サーバーには送らない。"""
        return self.public / SENT_NAME

    def sent(self) -> dict[str, dict]:
        """送った下書きの覚え。無い、読めない時は空（どれもまだ送っていない、と見る）。"""
        try:
            got = json.loads(self.sent_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in got.items() if isinstance(v, dict)} if isinstance(got, dict) else {}

    def mark_sent(self, public_id: str, text: str) -> None:
        """送れた全文の sha256 と時刻を覚える。書きかけで壊さないよう、隣に書いてから置き換える。"""
        got = self.sent()
        got[public_id] = {
            "sha256": text_sha256(text),
            "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        self.public.mkdir(parents=True, exist_ok=True)
        tmp = self.sent_path.with_name(f"{SENT_NAME}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(got, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.sent_path)

    def unsent_drafts(self) -> list[Path]:
        """まだ送っていない下書き（public/*.md のうち、今の全文の sha256 が覚えと違う物、覚えの無い物）。新しい順。"""
        if not self.public.is_dir():
            return []
        got = self.sent()
        out = []
        for path in self.public.glob("*.md"):
            if path.name.startswith(".") or not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if (got.get(path.stem) or {}).get("sha256") != text_sha256(text):
                out.append(path)
        return sorted(out, key=lambda p: p.stat().st_mtime, reverse=True)

    @property
    def connections(self) -> Path:
        return self.root / "connections.md"

    @property
    def settings(self) -> Path:
        return self.root / "seed.toml"

    @property
    def skill(self) -> Path:
        """手引きの写し。本人が直す物（記録の形 §9）。写すのは cli の seed init。畑に無ければプロジェクトの根の物。"""
        return self.shared("skill")

    def init(self) -> None:
        for d in (self.photos, self.observations, self.public):
            d.mkdir(parents=True, exist_ok=True)
        if not self.place.exists():
            self.place.write_text(f"## {H_DATA}\n{EMPTY}\n\n## {H_RECORD}\n{EMPTY}\n", encoding="utf-8")
        if not self.next.exists():
            self.next.write_text(
                "".join(f"## {h}\n{EMPTY}\n\n" for h in NEXT_HEADINGS).rstrip("\n") + "\n", encoding="utf-8"
            )
        if not self.connections.exists():
            self.connections.write_text("", encoding="utf-8")

    def observation_path(self, obs: Observation) -> Path:
        return self.observations / obs.filename

    def list_observations(self) -> list[Path]:
        if self.whole:
            return []
        return sorted(self.observations.glob("*.md")) if self.observations.exists() else []

    def previous_observation(self, before: Observation, within_m: float = 100.0) -> Observation | None:
        """同じ場所の、直前の観察。change を書くために読みに渡す。座標が無ければ直前の観察。

        同じ kind（自分の畑か候補地か）の物だけから選ぶ。候補地の観察と自分の畑の観察を比べないため。
        """
        cands = []
        here = _center(before)
        for path in self.list_observations():
            if path.name >= before.filename:
                continue
            obs = _read_or_skip(path)
            if obs is None or obs.kind != before.kind:
                continue
            there = _center(obs)
            if here and there and _distance_m(here, there) > within_m:
                continue
            cands.append(obs)
        return cands[-1] if cands else None

    def marks(self) -> list[Mark]:
        """観察（古い順）と plan.md から、本人の判定が付いた行を集める。読むだけで、何も書かない。

        一つの観察の中は ## Reading → ## Earlier reading の順、plan.md は最後に ## Plan → ## Earlier plan の順。
        """
        out: list[Mark] = []
        for path in self.list_observations():
            obs = _read_or_skip(path)
            if obs is not None:
                out += Mark.collect(obs, f"{obs.date} {obs.time}", "observation")
        if self.plan.exists():
            out += Mark.collect(Plan.read(self.plan), "plan", "plan")
        return out

    def _place_parts(self) -> tuple[str, list[tuple[str, str, str]]]:
        """place.md を (最初の見出しより前の文, [(題の名, 題, 元の字)]) に。元の字は見出しから次の見出しの前まで。"""
        text = self.place.read_text(encoding="utf-8") if self.place.exists() else ""
        matches = list(HEADING_RE.finditer(text))
        head = text[: matches[0].start()] if matches else text
        parts = []
        for i, m in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            parts.append((heading_arg(m["title"])[0], m["title"], text[m.start() : end]))
        return head, parts

    def _place_sections(self) -> tuple[list[Line], list[Line]]:
        """place.md の (data 行, record 行)。無ければ空。同じ見出しが二つあれば、行を一つにまとめる。"""
        got: dict[str, list[Line]] = {H_DATA: [], H_RECORD: []}
        for name, title, raw in self._place_parts()[1]:
            if name in got:
                got[name] += parse_lines(raw[raw.index("\n") + 1 :] if "\n" in raw else "")
        return got[H_DATA], got[H_RECORD]

    def place_data(self) -> list[Line]:
        """place.md の data 行。読みに添える。"""
        return self._place_sections()[0]

    def place_record(self) -> list[Line]:
        """place.md の record 行（場所について本人が確かめたこと）。読みに添える。"""
        return self._place_sections()[1]

    def _add_place(self, heading: str, lines: list[Line]) -> int:
        """place.md の ## Data か ## Record に、無い行だけを足す。足した数を返す（記録の形 §4）。

        ほかの物は元の位置と字のまま残す（検-053）: 最初の見出しより前の文、知らない見出しとその下の文。
        同じ見出しが二つあれば、行と行の形でない文を一つ目の位置にまとめる（行は消さない）。行の形でない文は、
        その見出しの行の後に置く（観察の書き戻しと同じ）。見出しが無ければ、終わりに足す。
        """
        head, parts = self._place_parts()
        lines_of: dict[str, list[Line]] = {H_DATA: [], H_RECORD: []}
        text_of: dict[str, str] = {H_DATA: "", H_RECORD: ""}
        for name, _, raw in parts:
            if name in lines_of:
                got, rest = split_block(raw[raw.index("\n") + 1 :] if "\n" in raw else "")
                lines_of[name] += got
                text_of[name] = join_text(text_of[name], rest)
        if heading == H_DATA:
            lines_of[H_DATA], added = _merge_data(lines_of[H_DATA], lines)
        else:
            have = {(l.key, l.text) for l in lines_of[heading]}
            new = [l for l in lines if (l.key, l.text) not in have]
            lines_of[heading] += new
            added = len(new)
        if not added:
            return 0

        def known(name: str) -> str:
            return render_section(name, lines_of[name], text_of[name])

        chunks: list[tuple[bool, str]] = []  # (知っている見出しか, 字)。知らない物は元の字のまま
        for name, _, raw in parts:
            if name not in lines_of:
                chunks.append((False, raw))
            elif not any(known_ and c.startswith(f"## {name}\n") for known_, c in chunks):
                chunks.append((True, known(name)))
        for name in (H_DATA, H_RECORD):
            if not any(known_ and c.startswith(f"## {name}\n") for known_, c in chunks):
                chunks.append((True, known(name)))
        out, prev_known = head, False
        for known_, c in chunks:
            # 書き直す見出しの前後には空行一つ（前の字が空行で終わっていれば足さない）。知らない物どうしは元の字のまま
            if (known_ or prev_known) and out.strip():
                out += "" if out.endswith("\n\n") else "\n" if out.endswith("\n") else "\n\n"
            out += c
            prev_known = known_
        write_atomic(self.place, out)
        return added

    def add_place_data(self, lines: list[Line]) -> int:
        """照会の行を place.md の ## Data に足す（無い物だけ。記録の形 §4）。足した数を返す。"""
        return self._add_place(H_DATA, lines)

    def add_place_record(self, lines: list[Line]) -> int:
        """本人の言葉を place.md の ## Record に足す（無い物だけ）。足した数を返す。"""
        return self._add_place(H_RECORD, lines)

    def add_connection(self, c: Connection) -> None:
        with self.connections.open("a", encoding="utf-8") as f:
            f.write(c.render() + "\n")

    def list_connections(self) -> list[Connection]:
        if not self.connections.exists():
            return []
        return [
            c for c in map(Connection.parse, self.connections.read_text(encoding="utf-8").splitlines()) if c
        ]
