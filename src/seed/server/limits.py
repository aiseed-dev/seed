# SPDX-License-Identifier: AGPL-3.0-or-later
"""上限（設計書 §7.3）。1 日の回数（token、IP、全体）と、usage から概算した 1 日の費用。
草の名（Pl@ntNet）は全体、人ごと、番地ごとに別に数え、Pl@ntNet の残りが少なければ閉じる（設計書 §5.31）。
もう一つ、門で間違えた回数（番地ごと、分の単位。Tries）と、記録に書く断った行の数（Denials）。
番地は net_of で揃える（IPv6 は /64 で一つ。一人が持つ範囲なので、番地を替えて数を逃れられないように）。

メモリ上の辞書だけで持ち、日付が変われば消す（Tries と Denials は時が過ぎれば消す。再起動でも消える）。token はハッシュ（sha256 の先頭 16 桁）で持つ。
写真と座標は、ここには一切入らない。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import re
import threading
import time
from collections import Counter, OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Self

from ..prompts import MAX_TOKENS

# 写真（1 回に送れる枚数、1 枚、合計の大きさ）
PHOTOS_MAX = 6
PHOTO_MAX = 2 * 1024 * 1024
PHOTOS_TOTAL_MAX = 8 * 1024 * 1024
CONNECT_PER_IP = 5  # token 無しの一言
CONNECT_PER_WHO = 5  # 門が通した相手（招待コードの呼び名。open なら番地）ごとの一言、1 日
# 草の名（/api/identify）。Pl@ntNet の一日 500 回の枠のうち、サーバーで使うのは SEED_DAILY_IDENTIFY まで
DAILY_IDENTIFY = 400  # 残りは動かす人の分（本人の PC の seed identify も同じ鍵なら同じ枠）
# 人ごと（門が通した呼び名）の 1 日。人ごと × 使う人の数が DAILY_IDENTIFY に収まるように決める（20 × 20 人 = 400）
PER_PERSON_IDENTIFY = 20
# Pl@ntNet が返す今日の残り（remaining）がこれ以下なら、こちらの数えが残っていても閉じる（ほかの使い道の分を残す）
PLANTNET_RESERVE = 50
# 門で間違えた回数（Tries）の既定。SEED_GATE_TRIES、SEED_GATE_WINDOW、SEED_GATE_BLOCK（秒）で変えられる
GATE_TRIES = 10  # GATE_WINDOW 秒の中でこの回数を間違えた番地を止める
GATE_WINDOW = 600
GATE_BLOCK = 600  # 止める長さ。止めている間は正しいコードでも断る
GATE_KEEP = 10_000  # 覚えておく番地の数。超えたら古い物から捨てる（メモリが大きくならないように）
# 断った行の数（Denials）。三つの組に分け、組ごとに DENY_WINDOW 秒の中の繰り返しを一行にまとめる。
# 試し（コードを当てる側）だけ、全部で DENY_WINDOW 秒に DENY_LINES 行まで
DENY_WINDOW = 60
DENY_LINES = 60
DENY_MISSING = "断った: missing ほか {n} 回（{k} の番地から {m} 分に。一行にまとめた）"
DENY_SUMMARY = "断った: {reason} ほか {n} 回（{ip} から {m} 分に。一行にまとめた）"
DENY_OVERFLOW = "断った: 行が多いので {m} 分に {cap} 行で止めた（書かなかった {n} 件）"
GATE_ACTION = "gate"  # まとめの行の、した事の欄
_SUMMED = (
    re.compile(r"^断った: (?:\S+ )?ほか (\d+) 回（.*から \d+ 分に。一行にまとめた）"),
    re.compile(r"^断った: 行が多いので .*（書かなかった (\d+) 件）"),
)
MISSING = "missing"


def net_of(ip: str) -> str:
    """数える時の番地。IPv4 はそのまま、IPv6 は /64（例 2001:db8:1:2::/64）。読めない物はそのまま。

    IPv4 を IPv6 の形で書いた物（::ffff:a.b.c.d）は IPv4 に戻す（/64 にすると IPv4 の全部が一つになるので）。
    範囲の付いた物（fe80::1%eth0）は、% から後ろを落としてから揃える（付いたままだと /64 にならず、番地ごとに数える）。
    """
    try:
        a = ipaddress.ip_address(ip.split("%", 1)[0] if "%" in ip else ip)
    except ValueError:
        return ip
    if a.version == 4:
        return ip
    if a.ipv4_mapped is not None:
        return str(a.ipv4_mapped)
    try:
        return str(ipaddress.ip_network(f"{a.exploded}/64", strict=False))
    except ValueError:
        return ip


# 100 万トークンあたりの US$。Opus 5.5 の値（設計書 §7.3）。ほかのモデルでも上限の目安としてこれを使う
PRICE_PER_M = {"input": 4.00, "output": 20.00, "cache_read": 0.20, "cache_write": 5.00}


# 一回の呼びの費用の見込み。呼ぶ前に取り置き、呼んだ後に実際の値で直す（検-043）。
# 読みも話すも出力は prompts.MAX_TOKENS まで。その全部を出力の単価で数えた値（16000 × $20/100 万 = $0.32）。
# 入力の分は、呼ぶ前に決まった上限が無いので入れない（呼んだ後の直しで足される）
RESERVE_USD = MAX_TOKENS * PRICE_PER_M["output"] / 1_000_000


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def cost_usd(usage: dict) -> float:
    """usage（input_tokens など）から費用を概算する。"""
    return (
        (usage.get("input_tokens") or 0) * PRICE_PER_M["input"]
        + (usage.get("output_tokens") or 0) * PRICE_PER_M["output"]
        + (usage.get("cache_read_input_tokens") or 0) * PRICE_PER_M["cache_read"]
        + (usage.get("cache_creation_input_tokens") or 0) * PRICE_PER_M["cache_write"]
    ) / 1_000_000


class LimitReached(Exception):
    """今日はここまで。理由の種類（token / ip / daily / budget）を持つ。"""

    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind


class Hold:
    """取り置いた費用の見込み。spend で実際の値に直し、close で残りを戻す（呼びが失敗した時）。

    with で使えば、抜ける時に close する。直した後と閉じた後は、もう戻さない。
    """

    def __init__(self, limits: Limits, usd: float) -> None:
        self.limits = limits
        self.usd = usd

    def spend(self, usage: dict) -> float:
        usd, self.usd = self.usd, 0.0
        return self.limits.spend(usage, usd)

    def close(self) -> None:
        if self.usd:
            usd, self.usd = self.usd, 0.0
            self.limits.spend({}, usd)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


@dataclass
class Limits:
    daily_reads: int
    per_token_reads: int
    per_ip_reads: int
    daily_usd: float
    daily_talks: int = 0  # 話す（/api/talk）の 1 日の回数。0 ならこの口は閉じる
    per_token_talks: int = 0  # 話すの、相手（招待コードか token）ごとの 1 日の回数
    daily_identify: int = DAILY_IDENTIFY  # 草の名の 1 日の回数（全体）。0 ならこの口は閉じる
    per_person_identify: int = PER_PERSON_IDENTIFY  # 草の名の、門が通した相手ごとの 1 日の回数
    day: str = ""
    by_token: Counter = field(default_factory=Counter)
    by_ip: Counter = field(default_factory=Counter)
    lookups_by_ip: Counter = field(default_factory=Counter)  # 照会。番地は net_of で揃える
    identifies_by_who: Counter = field(default_factory=Counter)
    identifies_by_ip: Counter = field(default_factory=Counter)  # 番地は net_of で揃える
    connects_by_ip: Counter = field(default_factory=Counter)
    connects_by_who: Counter = field(default_factory=Counter)
    connect_pairs: set = field(default_factory=set)  # （門の相手, 送り先）。同じ組は 1 日 1 回
    talks_by: Counter = field(default_factory=Counter)
    reads: int = 0
    talks: int = 0
    identifies: int = 0
    plantnet_remaining: int | None = None  # Pl@ntNet が最後に返した今日の残り。分からなければ None
    spent_usd: float = 0.0
    reserved_usd: float = 0.0  # 呼んでいる最中の見込み（日が変わっても消さない。直す時に戻す）
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @staticmethod
    def today() -> str:
        return dt.date.today().isoformat()

    def _roll(self) -> None:
        d = self.today()
        if d != self.day:
            self.day = d
            self.by_token.clear()
            self.by_ip.clear()
            self.lookups_by_ip.clear()
            self.connects_by_ip.clear()
            self.connects_by_who.clear()
            self.connect_pairs.clear()
            self.talks_by.clear()
            self.identifies_by_who.clear()
            self.identifies_by_ip.clear()
            self.reads = 0
            self.talks = 0
            self.identifies = 0
            self.plantnet_remaining = None
            self.spent_usd = 0.0

    def _over_budget(self, reserve: float) -> bool:
        """使った分と取り置いた分に、この回の見込みを足すと一日の上限を越えるか（鍵の中で呼ぶ）。"""
        held = self.spent_usd + self.reserved_usd
        return held >= self.daily_usd or held + reserve > self.daily_usd

    def take(self, token: str, ip: str, reserve: float = 0.0) -> Hold:
        """一回の読みを数え、費用の見込み reserve を取り置く。上限なら LimitReached。数えるのは呼ぶ前（失敗しても一回）。

        返す Hold で、呼んだ後に実際の値に直す（失敗したら close で取り置きを戻す）。
        並べて送られても、見た時の値に取り置きが入っているので、一日の上限を越えない。
        """
        h = token_hash(token)
        with self._lock:
            self._roll()
            if self.reads >= self.daily_reads:
                raise LimitReached("daily")
            if self._over_budget(reserve):
                raise LimitReached("budget")
            if self.by_token[h] >= self.per_token_reads:
                raise LimitReached("token")
            if self.by_ip[ip] >= self.per_ip_reads:
                raise LimitReached("ip")
            self.by_token[h] += 1
            self.by_ip[ip] += 1
            self.reads += 1
            self.reserved_usd += reserve
        return Hold(self, reserve)

    def take_talk(self, who: str, reserve: float = 0.0) -> Hold:
        """話すの一回（Claude を一回呼ぶ。道具の一往復も一回）を数え、見込みを取り置く。費用の上限は読みと共通。

        who は相手（招待コードか token。ハッシュにして持つ）。0 ならこの口は閉じている（closed）。
        """
        h = token_hash(who)
        with self._lock:
            self._roll()
            if self.daily_talks <= 0:
                raise LimitReached("closed")
            if self.talks >= self.daily_talks:
                raise LimitReached("daily")
            if self._over_budget(reserve):
                raise LimitReached("budget")
            if self.talks_by[h] >= self.per_token_talks:
                raise LimitReached("token")
            self.talks_by[h] += 1
            self.talks += 1
            self.reserved_usd += reserve
        return Hold(self, reserve)

    def take_lookup(self, ip: str) -> None:
        """照会（/api/lookup）の回数。外のサービスに出るので番地ごと（net_of）に読みの 3 倍まで。"""
        net = net_of(ip)
        with self._lock:
            self._roll()
            if self.lookups_by_ip[net] >= self.per_ip_reads * 3:
                raise LimitReached("ip")
            self.lookups_by_ip[net] += 1

    def take_identify(self, who: str, ip: str) -> None:
        """草の名（/api/identify）の一回。照会とは別に数える。

        全体（daily_identify。0 なら closed）、Pl@ntNet の残り（PLANTNET_RESERVE 以下なら reserve）、
        門が通した相手 who ごと（per_person_identify）、番地ごと（net_of。照会と同じ読みの 3 倍）。
        数えるのは呼ぶ前（読みと話すと同じ。Pl@ntNet が失敗しても一回）。外の枠は送った時に減るので。
        """
        net = net_of(ip)
        with self._lock:
            self._roll()
            if self.daily_identify <= 0:
                raise LimitReached("closed")
            if self.identifies >= self.daily_identify:
                raise LimitReached("daily")
            if self.plantnet_remaining is not None and self.plantnet_remaining <= PLANTNET_RESERVE:
                raise LimitReached("reserve")
            if self.identifies_by_who[who] >= self.per_person_identify:
                raise LimitReached("who")
            if self.identifies_by_ip[net] >= self.per_ip_reads * 3:
                raise LimitReached("ip")
            self.identifies_by_who[who] += 1
            self.identifies_by_ip[net] += 1
            self.identifies += 1

    def note_plantnet(self, remaining: int | None) -> None:
        """Pl@ntNet が返した今日の残りを覚える（次の take_identify で見る）。返らなかった時は前の値のまま。"""
        if remaining is None:
            return
        with self._lock:
            self._roll()
            self.plantnet_remaining = remaining

    def take_connect(self, ip: str) -> None:
        """token 無し（Web の閲覧ページ）の「一言を送る」の回数。IP ごとに 1 日 CONNECT_PER_IP 回。"""
        with self._lock:
            self._roll()
            if self.connects_by_ip[ip] >= CONNECT_PER_IP:
                raise LimitReached("ip")
            self.connects_by_ip[ip] += 1

    def take_connect_by(self, who: str, to: str, ip: str | None = None) -> None:
        """一言の回数。token の欄は送り手が選べるので、門が通した相手（who）で数える。

        同じ who から同じ to へは 1 日 1 回、who ごとに 1 日 CONNECT_PER_WHO 回。ip を渡せば番地ごとの上限も見る。
        全部通ってから数える（断られた回は数えない）。
        """
        with self._lock:
            self._roll()
            if (who, to) in self.connect_pairs:
                raise LimitReached("pair")
            if self.connects_by_who[who] >= CONNECT_PER_WHO:
                raise LimitReached("who")
            if ip is not None and self.connects_by_ip[ip] >= CONNECT_PER_IP:
                raise LimitReached("ip")
            self.connect_pairs.add((who, to))
            self.connects_by_who[who] += 1
            if ip is not None:
                self.connects_by_ip[ip] += 1

    def spend(self, usage: dict, reserved: float = 0.0) -> float:
        """使った費用を足す。reserved は、その回に取り置いた見込み（戻す）。"""
        cost = cost_usd(usage)
        with self._lock:
            self._roll()
            self.reserved_usd = max(0.0, self.reserved_usd - reserved)
            self.spent_usd += cost
        return cost

    def remaining(self) -> dict:
        with self._lock:
            self._roll()
            return {
                "reads": max(0, self.daily_reads - self.reads),
                "talks": max(0, self.daily_talks - self.talks),
                "usd": round(max(0.0, self.daily_usd - self.spent_usd - self.reserved_usd), 2),
            }


class Tries:
    """門で断った回数を、相手の番地ごとに数える。window 秒に tries 回を数えたら、その番地を block 秒止める。

    家のサーバーの招待コードは手で打つ 6 桁（百万通り）なので、家の網の中の別の機械から総当たりで試されないように。
    通した要求でも数は戻さない（同じ番地に正しい人と試す者がいる時に、試し続けられないように）。
    clock は差し替えられる（テスト）。
    """

    def __init__(
        self,
        tries: int = GATE_TRIES,
        window: float = GATE_WINDOW,
        block: float = GATE_BLOCK,
        keep: int = GATE_KEEP,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.tries = max(1, tries)
        self.window = max(1.0, float(window))
        self.block = max(1.0, float(block))
        self.keep = max(1, keep)
        self.clock = clock
        self._fails: OrderedDict[str, deque[float]] = OrderedDict()  # 古く間違えた番地が前
        self._until: dict[str, float] = {}  # 止めている番地 → 止め終える時
        self._lock = threading.Lock()

    def blocked(self, ip: str) -> float:
        """止めていれば残りの秒（0 より大きい）。止めていなければ 0。"""
        ip = net_of(ip)
        with self._lock:
            until = self._until.get(ip)
            if until is None:
                return 0.0
            left = until - self.clock()
            if left > 0:
                return left
            del self._until[ip]
            return 0.0

    def fail(self, ip: str) -> bool:
        """間違えた一回を数える。これで止め始めたら True。"""
        ip = net_of(ip)
        now = self.clock()
        with self._lock:
            q = self._fails.pop(ip, None) or deque()
            while q and q[0] <= now - self.window:
                q.popleft()
            q.append(now)
            started = len(q) >= self.tries
            if started:
                self._until[ip] = now + self.block
            else:
                self._fails[ip] = q  # 後ろに置き直す（新しく間違えた番地が後ろ）
            self._trim(now)
            return started

    def _trim(self, now: float) -> None:
        while len(self._fails) > self.keep:
            self._fails.popitem(last=False)
        if len(self._until) > self.keep:
            for ip in [ip for ip, u in self._until.items() if u <= now]:
                del self._until[ip]
            while len(self._until) > self.keep:  # まだ多ければ、早く止め終える物から捨てる
                del self._until[min(self._until, key=self._until.__getitem__)]


def denied_count(detail: str, summed: bool = True) -> int:
    """断った行が、いくつの要求の分か。まとめた行は書いてある数、ほかの断った行は 1、断った行でなければ 0。

    summed が False なら、まとめの形の文でも 1（まとめの行は、した事が gate の行だけ。ほかの行の文は数を偽れる）。
    """
    if not detail.startswith("断った"):
        return 0
    if summed:
        for pat in _SUMMED:
            if m := pat.match(detail):
                return int(m.group(1))
    return 1


class Denials:
    """記録に書く断った行を数で抑える。鍵の無い要求を送り続けて、記録を際限なく大きくされないように。

    三つの組に分け、組ごとに数える。どの組も、ほかの組の行を押し出せない。
    - コード無し（呼び名 ?、理由 missing）: window 秒に一つの組。初めの一回は一行、ほかは数と、
      揃えた番地の数（keep まで覚え、その先は回数だけ数える）。後で DENY_MISSING の一行。
    - 試し（呼び名 ?、ほかの理由）: 組は（揃えた番地、理由）。後で DENY_SUMMARY の一行。
      この組だけ全部で window 秒に lines 行まで。超えた分は数え、次の window 秒の初めに DENY_OVERFLOW の一行。
    - 名のある物（呼び名が ? でない）: 組は（呼び名、理由）。番地によらず、名ごと理由ごとに初めの一行を書く。
      後で、その呼び名で DENY_SUMMARY の一行（番地は初めの物。ほかの番地からも来ていれば「ほか」を付ける）。
      全体の上限は無い（呼び名は台帳の数まで）。
    まとめは window 秒が過ぎた後、次に何かを書く時に返す。覚える組は keep まで（超えたら古い物のまとめを返して捨てる）。
    返すのは書く行（呼び名、文）だけで、書くのは呼ぶ側（gate.Journal）。clock は差し替えられる（テスト）。
    """

    def __init__(
        self,
        window: float = DENY_WINDOW,
        lines: int = DENY_LINES,
        keep: int = GATE_KEEP,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.window = max(1.0, float(window))
        self.lines = max(1, lines)
        self.keep = max(1, keep)
        self.clock = clock
        self._miss: list | None = None  # [初めの時, まとめる数, 揃えた番地の集まり]
        self._guess: OrderedDict[tuple[str, str], list] = OrderedDict()  # （番地, 理由）→ [初めの時, 数]
        self._named: OrderedDict[tuple[str, str], list] = (
            OrderedDict()
        )  # （呼び名, 理由）→ [時, 数, 番地, ほか]
        self._start: float | None = None  # 試しの上限の window の初め
        self._used = 0  # その window に書いた試しの行
        self._dropped = 0  # その window に書かなかった試しの数
        self._lock = threading.Lock()

    def _minutes(self) -> int:
        return max(1, round(self.window / 60))

    # ---- 試しの組の上限

    def _roll(self, now: float, out: list[tuple[str, str]]) -> None:
        if self._start is not None and now >= self._start + self.window:
            if self._dropped:
                out.append(("?", DENY_OVERFLOW.format(m=self._minutes(), cap=self.lines, n=self._dropped)))
            self._start, self._used, self._dropped = None, 0, 0

    def _room(self, now: float, out: list[tuple[str, str]]) -> bool:
        """試しの組に一行の空きがあれば使って True。"""
        self._roll(now, out)
        if self._start is None:
            self._start = now
        if self._used < self.lines:
            self._used += 1
            return True
        return False

    # ---- まとめの行

    def _miss_line(self, out: list[tuple[str, str]]) -> None:
        _s, n, nets = self._miss  # type: ignore[misc]
        self._miss = None
        if n > 0:
            out.append(("?", DENY_MISSING.format(n=n, k=len(nets), m=self._minutes())))

    def _guess_line(self, key: tuple[str, str], n: int, now: float, out: list[tuple[str, str]]) -> None:
        if n <= 0:
            return
        if self._room(now, out):
            net, reason = key
            out.append(("?", DENY_SUMMARY.format(reason=reason, n=n, ip=net, m=self._minutes())))
        else:
            self._dropped += n

    def _named_line(self, key: tuple[str, str], got: list, out: list[tuple[str, str]]) -> None:
        _s, n, net, more = got
        if n > 0:
            actor, reason = key
            where = f"{net} ほか" if more else net
            line = DENY_SUMMARY.format(reason=reason, n=n, ip=where, m=self._minutes())
            out.append((actor, " ".join(line.split())))  # 理由が空なら空白を一つに

    def _expire(self, now: float, out: list[tuple[str, str]]) -> None:
        self._roll(now, out)
        if self._miss is not None and self._miss[0] + self.window <= now:
            self._miss_line(out)
        while self._guess:
            key, (start, n) = next(iter(self._guess.items()))
            if start + self.window > now:
                break
            del self._guess[key]
            self._guess_line(key, n, now, out)
        while self._named:
            key, got = next(iter(self._named.items()))
            if got[0] + self.window > now:
                break
            del self._named[key]
            self._named_line(key, got, out)

    def flush(self) -> list[tuple[str, str]]:
        """window 秒が過ぎた組のまとめの行と、試しの上限で止めた分の行。（呼び名、文）の並び。"""
        out: list[tuple[str, str]] = []
        with self._lock:
            self._expire(self.clock(), out)
        return out

    def take(self, ip: str, actor: str = "?", reason: str = "") -> tuple[list[tuple[str, str]], bool]:
        """断った一回。（先に書く行、この一回の行を書くか）。"""
        now = self.clock()
        net = net_of(ip)
        actor = actor or "?"
        out: list[tuple[str, str]] = []
        with self._lock:
            self._expire(now, out)
            if actor != "?":
                return out, self._take_named((actor, reason), net, now, out)
            if reason == MISSING:
                if self._miss is None:
                    self._miss = [now, 0, {net}]
                    return out, True
                self._miss[1] += 1
                if len(self._miss[2]) < self.keep:
                    self._miss[2].add(net)
                return out, False
            return out, self._take_guess((net, reason), now, out)

    def _take_named(self, key: tuple[str, str], net: str, now: float, out: list[tuple[str, str]]) -> bool:
        got = self._named.get(key)
        if got is not None:
            got[1] += 1
            got[3] = got[3] or net != got[2]
            return False
        self._named[key] = [now, 0, net, False]
        while len(self._named) > self.keep:
            old, g = self._named.popitem(last=False)
            self._named_line(old, g, out)
        return True

    def _take_guess(self, key: tuple[str, str], now: float, out: list[tuple[str, str]]) -> bool:
        got = self._guess.get(key)
        if got is not None:
            got[1] += 1
            return False
        self._guess[key] = [now, 0]
        while len(self._guess) > self.keep:
            old, (_s, n) = self._guess.popitem(last=False)
            self._guess_line(old, n, now, out)
        if self._room(now, out):
            return True
        self._dropped += 1
        return False

    def pending(self) -> int:
        """数えたが、まだ書いていない要求の数。"""
        with self._lock:
            return (
                (self._miss[1] if self._miss is not None else 0)
                + sum(g[1] for g in self._guess.values())
                + sum(g[1] for g in self._named.values())
                + self._dropped
            )
