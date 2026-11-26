# SPDX-License-Identifier: AGPL-3.0-or-later
"""検-043 の費用: 呼ぶ前に見込みを取り置き、呼んだ後に実際の値との差を直す（失敗したら取り置きを戻す）。

前は「呼ぶ前に見て、呼んだ後に足す」ので、並べて送ると、見た時はどれも 0 で、全部が通って一日の上限を越えた。
見込みは一回の上限（prompts.MAX_TOKENS の出力を全部使った時の費用）。
"""

import asyncio
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from seed import lookup as L
from seed import prompts as PR
from seed.server import limits as LM
from seed.server import read as RD
from seed.server.main import create_app
from seed.server.settings import Settings

JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 100
INVITE = "inv-test-code-1234"
N = 6


@pytest.fixture(autouse=True)
def no_lookup(monkeypatch):
    monkeypatch.setattr(L, "_load", lambda: None)
    L.clear_cache()
    yield
    L.clear_cache()


def test_reserve_is_the_cost_of_the_whole_output():
    assert LM.RESERVE_USD == pytest.approx(PR.MAX_TOKENS * LM.PRICE_PER_M["output"] / 1_000_000)
    assert LM.RESERVE_USD == pytest.approx(0.32)


def lim(usd=1.0) -> LM.Limits:
    return LM.Limits(daily_reads=100, per_token_reads=100, per_ip_reads=100, daily_usd=usd, daily_talks=100,
                     per_token_talks=100)  # fmt: skip


def test_reservations_count_against_the_day():
    lm = lim(1.0)
    holds = [lm.take(f"t{i}" * 8, "1.2.3.4", reserve=0.32) for i in range(3)]
    with pytest.raises(LM.LimitReached) as e:
        lm.take("t9" * 8, "1.2.3.4", reserve=0.32)  # 0.96 + 0.32 > 1.0
    assert e.value.kind == "budget"
    with pytest.raises(LM.LimitReached):
        lm.take_talk("x", reserve=0.32)  # 話すも同じ枠
    assert lm.remaining()["usd"] == pytest.approx(0.04, abs=0.01)
    # 実際の値で直す: 取り置き 0.32 を戻し、0.05 を足す
    assert holds[0].spend({"output_tokens": 2500}) == pytest.approx(0.05)
    assert lm.spent_usd == pytest.approx(0.05) and lm.reserved_usd == pytest.approx(0.64)
    # 失敗（usage 無し）は取り置きを戻すだけ
    holds[1].close()
    assert lm.reserved_usd == pytest.approx(0.32)
    holds[1].close()  # 二度目は何もしない
    holds[1].spend({"output_tokens": 1000})  # 閉じた後は取り置きを戻さない
    assert lm.reserved_usd == pytest.approx(0.32)
    with holds[2]:
        pass
    assert lm.reserved_usd == pytest.approx(0.0)
    lm.take("t9" * 8, "1.2.3.4", reserve=0.32)  # 空いたので通る


def test_reads_are_still_counted_before_the_call():
    lm = LM.Limits(daily_reads=2, per_token_reads=5, per_ip_reads=5, daily_usd=10.0)
    lm.take("a" * 16, "ip", reserve=0.32)
    lm.take("b" * 16, "ip", reserve=0.32)
    with pytest.raises(LM.LimitReached) as e:
        lm.take("c" * 16, "ip", reserve=0.32)
    assert e.value.kind == "daily"


def settings(tmp_path, usd) -> Settings:
    return Settings(
        api_key="test-key",
        public_dir=tmp_path / "public",
        daily_usd=usd,
        daily_reads=200,
        per_token_reads=50,
        per_ip_reads=50,
        daily_talks=50,
        per_token_talks=50,
        model="claude-opus-5-5",
        skill_dir=tmp_path / "no-skill",
        invites={INVITE: "てすと"},
        open=True,
    )


@pytest.fixture
def slow_calls(monkeypatch):
    """Claude の呼びを、全部の要求が門と上限を過ぎるまで待たせる（並べて送った形）。一回の費用は見込みと同じ $0.32。"""
    seen = SimpleNamespace(n=0, lock=threading.Lock(), go=threading.Event(), fail=False)

    async def call(client, **kwargs):
        with seen.lock:
            seen.n += 1
        await asyncio.to_thread(seen.go.wait, 10)
        if seen.fail:
            raise RD.ReadError(503, "busy")
        payload = '{"lines": []}'
        return SimpleNamespace(
            stop_reason="end_turn",
            stop_details=None,
            content=[SimpleNamespace(type="text", text=payload)],
            model="claude-opus-5-5",
            usage=SimpleNamespace(
                input_tokens=0,
                output_tokens=PR.MAX_TOKENS,
                cache_read_input_tokens=0,
                cache_creation_input_tokens=0,
            ),
        )

    monkeypatch.setattr(RD, "call", call)
    return seen


def run_together(fns) -> list:
    out = [None] * len(fns)

    def one(i):
        out[i] = fns[i]()

    ts = [threading.Thread(target=one, args=(i,)) for i in range(len(fns))]
    for t in ts:
        t.start()
    return ts, out


def wait_then_release(seen, ts, want: int):
    for _ in range(200):
        if seen.n >= want and sum(t.is_alive() for t in ts) <= want:
            break
        threading.Event().wait(0.05)
    seen.go.set()
    for t in ts:
        t.join(15)


def post_read(c, i):
    files = [("photos", ("1.jpg", JPEG, "image/jpeg"))]
    return c.post("/api/read", data={"token": f"tok-{i:02d}" + "x" * 16}, files=files)


def post_talk(c, i):
    body = {
        "messages": [{"role": "user", "content": [{"type": "text", "text": "こんにちは"}]}],
        "invite": f"c{i}" * 8,
    }
    return c.post("/api/talk", json=body)


@pytest.mark.parametrize("post", [post_read, post_talk])
def test_parallel_calls_do_not_cross_the_daily_budget(tmp_path, slow_calls, post):
    c = TestClient(create_app(settings(tmp_path, 1.0)))  # 見込み 0.32 が三つまで
    ts, out = run_together([lambda i=i: post(c, i) for i in range(N)])
    wait_then_release(slow_calls, ts, 3)
    codes = sorted(r.status_code for r in out)
    assert codes == [200] * 3 + [429] * (N - 3), [r.text for r in out]
    assert all(r.json()["kind"] == "budget" for r in out if r.status_code == 429)
    lm = c.app.state.limits
    assert lm.spent_usd <= 1.0 and lm.reserved_usd == pytest.approx(0.0)
    assert slow_calls.n == 3


def test_a_failed_call_gives_the_reservation_back(tmp_path, slow_calls):
    slow_calls.fail = True
    slow_calls.go.set()
    c = TestClient(create_app(settings(tmp_path, 0.5)))
    for i in range(3):
        assert post_read(c, i).status_code == 503  # 失敗しても、取り置きは戻るので次も呼べる
    lm = c.app.state.limits
    assert lm.reserved_usd == pytest.approx(0.0) and lm.spent_usd == 0.0
    assert c.get("/health").json()["remaining"]["usd"] == 0.5
