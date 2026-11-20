# SPDX-License-Identifier: AGPL-3.0-or-later
"""手引きが決める物（設計書 §5.21）。`SKILL.md` の前書きの `seed:` の欄を読む。

欄が無い手引き、欄の中に無い物は、今の値（自然農法の手引き）になる。前書きが壊れていれば今の値で動き、
何が読めなかったかを problem に一行で持つ。手引きは、場所の skill/、プロジェクトの skill/、パッケージの順に探す
（Folder.skill と cli.package_skill。local.system_prompt と同じ順）。
"""

from __future__ import annotations

import dataclasses
from importlib import resources
from pathlib import Path

import yaml

from . import records as R
from .prompts import KEY_WORDS

DEFAULT_PLACE = "畑"
DEFAULT_PLACE_EN = "field"
DEFAULT_READ = "06-畑を読む.md"
DEFAULT_PLAN = "09-栽培計画.md"
# 読む側の章（作者の得意: 地質と土、生物）。読みにも計画にも添える
DEFAULT_SCIENCE = ("02-地質と土.md", "04-生物.md")
# 芯の key。手引きが書かなくても在る（写真のタグ、草ごとの読み、変化、次に撮る物はこれに拠る）
CORE_KEYS = (
    "overall",
    "plants",
    "dominant",
    "tags",
    "zone",
    "change",
    "basis",
    "uncertain",
    "next_to_observe",
)
LAST_KEYS = ("basis", "uncertain", "next_to_observe")  # いつも最後
FARM = "farm"  # 自然農法の手引き（パッケージの skill/）の名


@dataclasses.dataclass(frozen=True)
class Handbook:
    """手引きの決める物。reading は (key, 一言) の並び（書いた順。芯の key を足した後）。"""

    place: str = DEFAULT_PLACE
    place_en: str = DEFAULT_PLACE_EN
    read: str = DEFAULT_READ
    plan: str = DEFAULT_PLAN
    science: tuple[str, ...] = DEFAULT_SCIENCE
    reading: tuple[tuple[str, str], ...] = tuple((k, KEY_WORDS.get(k, "")) for k in R.READING_KEYS)
    problem: str = ""  # 前書きが読めなかった時の一行。読めれば空
    written: tuple[str, ...] = ()  # 手引きが自分で書いた key（芯を既定の言い方で足した分は入らない）

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(k for k, _ in self.reading)

    @property
    def words(self) -> dict[str, str]:
        return dict(self.reading)

    @property
    def default(self) -> bool:
        """今の値（自然農法）のままか。problem は見ない。"""
        return dataclasses.replace(self, problem="") == DEFAULT

    def place_word(self, language: str) -> str:
        return self.place if language == "ja" else self.place_en

    def label(self, key: str) -> str:
        """手引きの一言の、最初の「。」までの語（アプリで見せる名）。一言が無ければ key。"""
        word = self.words.get(key, "")
        return word.split("。", 1)[0].strip() or key


DEFAULT = Handbook()


def _file_name(v: object) -> bool:
    return isinstance(v, str) and bool(v) and "/" not in v and "\\" not in v and v not in (".", "..")


def _with_core(given: dict[str, str]) -> tuple[tuple[str, str], ...]:
    """手引きの key の後ろに、無い芯の key を芯の順で足す。basis、uncertain、next_to_observe はいつも最後。"""
    out = [(k, w) for k, w in given.items() if k not in LAST_KEYS]
    out += [(k, KEY_WORDS[k]) for k in CORE_KEYS if k not in given and k not in LAST_KEYS]
    out += [(k, given.get(k) or KEY_WORDS[k]) for k in LAST_KEYS]
    return tuple(out)


def _from_block(block: object) -> Handbook:
    """`seed:` の欄 → Handbook。形の違う物があれば ValueError（呼ぶ側が今の値に戻す）。"""
    if block is None:
        return DEFAULT
    if not isinstance(block, dict):
        raise TypeError("seed: は鍵と値の組")
    kw: dict = {}
    for name in ("place", "place_en"):
        if name in block:
            v = block[name]
            if not isinstance(v, str) or not v.strip():
                raise ValueError(f"seed.{name} は文字")
            kw[name] = v.strip()
    if "read" in block:
        if not _file_name(block["read"]):
            raise ValueError("seed.read は章のファイルの名")
        kw["read"] = block["read"]
    if "plan" in block:
        v = block["plan"]
        if v not in (None, "") and not _file_name(v):
            raise ValueError("seed.plan は章のファイルの名か空")
        kw["plan"] = v or ""
    if "science" in block:
        v = block["science"] or []
        if not isinstance(v, list) or not all(_file_name(x) for x in v):
            raise ValueError("seed.science は章のファイルの名の並び")
        kw["science"] = tuple(v)
    if "reading" in block:
        v = block["reading"]
        if not isinstance(v, dict) or not v:
            raise ValueError("seed.reading は key と一言の組")
        for k, w in v.items():
            if not isinstance(k, str) or not R.KEY_RE.match(k):
                raise ValueError(f"seed.reading の key の形が違う: {k!r}")
            if not isinstance(w, str) or not w.strip() or "\n" in w.strip():
                raise ValueError(f"seed.reading.{k} は一行の文字")
        kw["reading"] = _with_core({k: w.strip() for k, w in v.items()})
        kw["written"] = tuple(v)
    return Handbook(**kw)


def parse(text: str, where: str = "SKILL.md") -> Handbook:
    """SKILL.md の文 → Handbook。読めない所があれば今の値で、problem に一行。"""
    try:
        front, _ = R.split_front(text.replace("\r\n", "\n"))
        return _from_block(front.get("seed"))
    except (yaml.YAMLError, TypeError, ValueError) as e:
        why = str(e).splitlines()[0] if str(e) else type(e).__name__
        return dataclasses.replace(DEFAULT, problem=f"{where}: {why}")


def skill_md(folder: R.Folder) -> Path | None:
    """その場所に当たる SKILL.md。場所の skill/（無ければプロジェクトの物）→ パッケージの順。"""
    from .cli import package_skill

    for root in (folder.skill, package_skill()):
        if root is not None and (root / "SKILL.md").is_file():
            return root / "SKILL.md"
    return None


def load(folder: R.Folder) -> Handbook:
    """その場所の手引き。SKILL.md が無ければ今の値。"""
    path = skill_md(folder)
    if path is None:
        return DEFAULT
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        return dataclasses.replace(DEFAULT, problem=f"{path}: {e}")
    return parse(text, str(path))


# ---------------------------------------------------------------- パッケージの手引き（seed handbook list / use）


def package_handbooks() -> Path | None:
    """ほかの場面の手引きの置き場（handbooks/<名>/）。入れた物 → 開発中のリポジトリの順（cli.package_skill と同じ）。"""
    import sys

    try:
        p = resources.files("seed") / "handbooks"
        if p.is_dir():
            return Path(str(p))
    except (ModuleNotFoundError, TypeError):
        pass
    shared = Path(sys.prefix) / "share" / "seed-farm" / "handbooks"  # pyproject の data-files の行き先
    repo = Path(__file__).resolve().parents[2] / "handbooks"
    for p in (shared, repo):
        if p.is_dir():
            return p
    return None


def available() -> dict[str, Path]:
    """名 → 手引きのフォルダー。自然農法の手引きは farm（パッケージの skill/）。"""
    from .cli import package_skill

    out: dict[str, Path] = {}
    farm = package_skill()
    if farm is not None:
        out[FARM] = farm
    base = package_handbooks()
    for d in sorted(base.iterdir()) if base is not None else []:
        if d.is_dir() and (d / "SKILL.md").is_file() and d.name != FARM:
            out[d.name] = d
    return out


def _front_line(skill_dir: Path, key: str) -> str:
    """SKILL.md の前書きの key の一行目。無いか読めなければ空。"""
    try:
        front, _ = R.split_front((skill_dir / "SKILL.md").read_text(encoding="utf-8").replace("\r\n", "\n"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError, TypeError, AttributeError):
        return ""
    text = str(front.get(key) or "").strip() if isinstance(front, dict) else ""
    return text.splitlines()[0] if text else ""


def description(skill_dir: Path) -> str:
    """SKILL.md の前書きの description の一行目。無ければ空。"""
    return _front_line(skill_dir, "description")


def front_name(skill_dir: Path) -> str:
    """SKILL.md の前書きの name（同じ手引きかを見る。seed handbook use）。無ければ空。"""
    return _front_line(skill_dir, "name")
