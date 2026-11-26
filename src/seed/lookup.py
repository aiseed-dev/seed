# SPDX-License-Identifier: AGPL-3.0-or-later
"""座標からの照会（設計書 §2.2、§7.2）。元の資料は `seed.sources`（seed-farm[lookup] が入っていれば使え、無ければ空の data）。

結果は `- <key>: <text>（出典: <名前>、確認日 <日>）` の data 行にする。本人の言語が日本語なら、英語の枠だけを日本語にする（`lookup_ja`）。
照会はネットに出るので、座標を小数 3 桁に丸めた鍵で 24 時間メモリに置く（置くのは照会の元の行で、
言語ごとの文はそのつど作る）。元の座標はどこにも書かない。
"""

from __future__ import annotations

import datetime as dt
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait

from . import lookup_ja
from . import records as R
from .prompts import clean_text

CACHE_SECONDS = 24 * 3600
WALL_SECONDS = 40  # 一回の照会に待つ長さ。遅い元は落とす
# 届かなかった元を引き直すまでの間。その間は覚えた答え（「届かなかった」の行）を返す。外の元が答えずに止まっている間、
# 同じ座標の照会のたびに WALL_SECONDS 待たせないため（検-067 の 2）
RETRY_SECONDS = 10 * 60
# (seed.sources の名前, data 行の key, 日本だけか)。周りの岩（rocks_jp）と地質図カタログ（sheet_jp）は
# 一回に何十も問い合わせるので使わない。Wikipedia の近くの記事も数が多いので使わない
USED = (
    ("address_jp", "place_name", True),
    ("parcel_jp", "parcel", True),
    ("elevation_jp", "elevation", True),
    ("elevation", "elevation", False),
    ("landform_jp", "landform", True),
    ("geology_jp", "geology", True),
    ("geology", "geology", False),
    ("faults_jp", "hazard", True),
    ("hazard_jp", "hazard", True),
    ("soil_jp", "soil", True),
    ("soil", "soil", False),
    ("historic", "history", False),
)
JP_BOX = (20.0, 46.0, 122.0, 154.0)  # 日本の照会元を使う範囲（緯度、経度のおおよその箱）
# 箱には朝鮮半島なども入る。日本の照会元のうち、日本の中でだけ値を返す物（住所、筆、日本の標高、地形分類、
# シームレス地質図、日本土壌インベントリー）の届いた物が、どれも「ここには無い」と答えたら、世界の資料を足す（検-050）。
# 値は、その元が「無い」と言う時の文（sources/jp.py の行の枠）。data の行で、これを含まない物が一つ在れば日本の中。
# 芯は住所の元。住所の元が届いて「無い」と答えなかった時は、日本の外とは見ない（_outside_japan）。
# 活断層図とハザードの「外にある」「地図が無い」は、日本の中でも出るので見ない
JP_NONE = {
    "address_jp": ("Address: none at this point",),
    "parcel_jp": ("lies in no parcel",),
    "elevation_jp": ("Elevation: no value here",),
    "landform_jp": ("Landform: not mapped at this point",),
    "geology_jp": (),
    "soil_jp": ("has no tile here", "not mapped at this point"),
}
WORLD = ("elevation", "geology", "soil")  # 日本の照会元が土地の資料を返さない時に足す、世界の粗い地図
NOT_REACHED = ""  # 元の一行がこれなら、その元は答えなかった（時間切れか誤り）
# 文の頭は records の印（place.md の ## Data で、届いた時に消す行を見分ける）
NOT_REACHED_TEXT = {
    "en": R.NOT_REACHED_HEADS["en"] + "{src} did not answer, so this was not looked up",
    "ja": R.NOT_REACHED_HEADS["ja"] + "{src} が答えず、調べていない",
}

FN_LINE_RE = re.compile(r"^- `(?P<kind>data|reference)` (?P<text>.+?)\s+— (?P<src>.+)$")
URL_TAIL_RE = re.compile(r",?\s*https?://\S+$")

# 座標の鍵 → (覚えた時, 元ごとの答え, 元の名 → 出典名, 前に引いた時)
_cache: dict[tuple[float, float], tuple[float, dict, dict[str, str], float]] = {}
_lock = threading.Lock()


def _load():
    """seed.sources から (Point, {名前: 関数}, {名前: 出典名}) を取る。部品（numpy、pillow）が無ければ None。"""
    try:
        from .sources import Point, world
    except ImportError:  # seed-farm[lookup] が入っていない。照会しないだけ
        return None
    return Point, dict(world.SOURCES), dict(world.NAMES)


def available() -> bool:
    return _load() is not None


def in_japan(lat: float, lon: float) -> bool:
    s, n, w, e = JP_BOX
    return s <= lat <= n and w <= lon <= e


def to_line(key: str, fn_line: str, fallback_source: str, day: str, language: str = "en") -> R.Line | None:
    """元の一行 → seed の data 行。出典の取れない行は捨てる。日本語なら英語の枠を置き換える。"""
    m = FN_LINE_RE.match(fn_line.strip())
    if not m:
        return None
    text = m["text"].strip().rstrip("。.").strip()
    src = URL_TAIL_RE.sub("", m["src"]).strip()
    src = re.sub(r"^出典[：:]\s*", "", src) or fallback_source
    if not text or not src:
        return None
    if lookup_ja.is_ja(language):
        text = lookup_ja.to_ja(text)
    return R.Line(key, f"{clean_text(text)}（出典: {clean_text(src)}、確認日 {day}）")


def _run(
    plan: list[tuple[str, str]], sources: dict, site, seconds: float
) -> dict[tuple[str, str], list | None]:
    """plan の元を並べて引く。(名, key) → 元の行。時間切れか誤りの元は None。"""
    if not plan:
        return {}
    pool = ThreadPoolExecutor(max_workers=max(1, len(plan)))
    futures = {pool.submit(sources[name], site): (name, key) for name, key in plan}
    done, _ = wait(futures, timeout=max(0.0, seconds))
    pool.shutdown(wait=False, cancel_futures=True)
    out: dict[tuple[str, str], list | None] = {}
    for f, nk in futures.items():
        out[nk] = f.result()[0] if f in done and f.exception() is None else None
    return out


def _says_none(name: str, lines: list) -> bool:
    """元の行に「ここには無い」の data 行が在るか。"""
    return any(s.lstrip().startswith("- `data`") and any(w in s for w in JP_NONE[name]) for s in lines)


def _outside_japan(got: dict[tuple[str, str], list | None]) -> bool:
    """箱の中でも日本の外と見るか。芯は住所の元（国土地理院の逆ジオコーダ）: 住所の元が届いて「ここには無い」と答え、
    ほかの見分けに使う元（JP_NONE）の届いた物のどれも、日本の中でだけ出る値（筆、標高など）を返さなかった時だけ True。

    住所の元が届かなかった時（網が切れた、時間切れ）は、ほかの元が「無い」と答えていても False（筆の元は、日本の中でも
    畑でない所では「無い」と答える。検-050 の残り）。世界の資料は足さず、届かなかった行だけが出て、後で引き直す。
    """
    address = got.get(("address_jp", "place_name"))
    if address is None or not _says_none("address_jp", address):
        return False
    for (name, _key), lines in got.items():
        if name not in JP_NONE or lines is None:
            continue
        for s in lines:
            if s.lstrip().startswith("- `data`") and not any(w in s for w in JP_NONE[name]):
                return False
    return True


Got = dict[tuple[str, str], tuple[str, list | None]]  # (名, key) → (引いた日, 元の行。届かなければ None)


def _fetch(lat: float, lon: float, have: Got | None = None) -> tuple[Got, dict[str, str]]:
    """照会の元を引く（言語に依らない）。have に届いた答えが在る元は引かない（届かなかった元だけを引き直す）。

    (元ごとの答え, 元の名 → 出典名) を返す。部品が無ければ ({}, {})。
    """
    loaded = _load()
    if loaded is None:
        return {}, {}
    point_cls, sources, names = loaded
    got: Got = dict(have or {})
    day = dt.date.today().isoformat()
    site = point_cls(lat=lat, lon=lon, country="JP" if in_japan(lat, lon) else "")
    jp = site.country == "JP"
    plan = [(name, key) for name, key, jp_only in USED if name in sources and (jp or not jp_only)]
    if jp:
        # 日本では国の照会があるので、世界の粗い地図（標高、地質、土壌）は使わない
        plan = [(n, k) for n, k in plan if n.endswith("_jp") or n == "historic"]
    if jp and have is not None and any(n in WORLD for n, _ in have):
        plan += [nk for nk in have if nk[0] in WORLD]  # 前に世界の資料を足した所は、今回も同じ元
    start = time.monotonic()

    def ask(todo: list[tuple[str, str]], seconds: float) -> None:
        todo = [nk for nk in todo if nk not in got or got[nk][1] is None]
        got.update({nk: (day, lines) for nk, lines in _run(todo, sources, site, seconds).items()})

    ask(plan, WALL_SECONDS)
    if jp and _outside_japan({nk: lines for nk, (_, lines) in got.items()}):
        # 箱の中でも日本の外（朝鮮半島など）。残りの時間で世界の資料を足す
        more = [(n, k) for n, k, jp_only in USED if n in WORLD and n in sources and not jp_only]
        ask(more, WALL_SECONDS - (time.monotonic() - start))
    return got, {n: names.get(n, n) for n, _ in got}


def _ordered(got: Got, names: dict[str, str]) -> list[tuple[str, str, str, str]]:
    """(key, 元の一行, 出典名, 引いた日) を USED の順に。届かなかった元は元の一行が NOT_REACHED の一つ。"""
    out = []
    for name, key, _jp_only in USED:
        if (name, key) not in got:
            continue
        day, lines = got[(name, key)]
        src = names.get(name, name)
        if lines is None:  # 届かなかった。黙って落とさず、調べていない事を一行に
            out.append((key, NOT_REACHED, src, day))
            continue
        out += [(key, s, src, day) for s in lines]
    return out


def data_lines(lat: float, lon: float, language: str = "en") -> list[R.Line]:
    """座標 → 本人の言語の data 行。照会の部品が無ければ []。同じ 3 桁の座標は 24 時間使い回す。

    覚えるのは元ごとの答え。届かなかった元は、前に引いた時から RETRY_SECONDS たった後の照会で、その元だけを
    引き直す（その時だけの事が多い。一日「調べていない」のままにしない。間の内は覚えた答えを返す）。届いた元の答えは、
    24 時間、覚えた物を使う。
    """
    k = (round(float(lat), 3), round(float(lon), 3))
    now = time.monotonic()
    retry = False
    with _lock:
        hit = _cache.get(k)
        if not (hit and now - hit[0] < CACHE_SECONDS):
            hit = None
            for old in [c for c, (t, *_) in _cache.items() if now - t >= CACHE_SECONDS]:
                del _cache[old]
        elif any(lines is None for _, lines in hit[1].values()) and now - hit[3] >= RETRY_SECONDS:
            retry = True
            _cache[k] = (*hit[:3], now)  # 引き直す前に時を覚える（同じ時に来たほかの照会は引き直さない）
    if hit is None:
        got, names = _fetch(*k)
        with _lock:
            _cache[k] = (now, got, names, now)
    else:
        t, got, names, _tried = hit
        if retry:
            got, more = _fetch(*k, have=got)
            names = {**names, **more}
            with _lock:
                _cache[k] = (t, got, names, now)  # 覚えた時は前のまま（届いた元の 24 時間は延ばさない）
    out = [
        not_reached(key, src, day, language) if s == NOT_REACHED else to_line(key, s, src, day, language)
        for key, s, src, day in _ordered(got, names)
    ]
    return [x for x in out if x]


def not_reached(key: str, src: str, day: str, language: str = "en") -> R.Line:
    """答えなかった元の一行。今の data 行と同じ形（出典と確認日）で、調べていない事が本人に見える。"""
    text = NOT_REACHED_TEXT["ja" if lookup_ja.is_ja(language) else "en"].format(src=clean_text(src))
    return R.Line(key, f"{text}（出典: {clean_text(src)}、確認日 {day}）")


def clear_cache() -> None:
    with _lock:
        _cache.clear()
