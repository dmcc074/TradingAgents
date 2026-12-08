"""specs/18 A (T1): the clock-skew measure takes the minimum of N l2Book samples.

The l2Book ``time`` is the last book update, never in the future, so the single-sample error is one-sided (reads
ahead). E5 below is a real probe on the server on 2026-12-08 with its clock 0.2 ms from NTP (chrony): local
mid-RTT minus book time, 20 samples per coin. These are latency measurements, not market data.
"""

from __future__ import annotations

import random

import pytest

from tests.conftest import impl

E5_BTC = [176, 219, 227, 244, 261, 323, 335, 347, 424, 434, 437, 470, 508, 508, 524, 611, 617, 635, 697, 831]
E5_ETH = [201, 245, 279, 284, 338, 358, 381, 411, 412, 423, 462, 507, 526, 549, 578, 611, 617, 672, 700, 755]
E5 = E5_BTC + E5_ETH
LOCAL_MS = 1_765_000_000_000.0          # arbitrary fixed "now"; only differences matter


class FakeExchange:
    """Replays skews: each sample's local mid-RTT is LOCAL_MS and the book time is LOCAL_MS - skew.

    An entry of None makes that sample fail (as an HTTP error would)."""

    def __init__(self, skews: list[float | None], *, warmup: bool = True) -> None:
        self.skews = list(skews)
        self.calls = 0
        self.warm_pending = warmup
        self.sleeps: list[float] = []

    async def post(self, body: dict) -> dict:
        assert body == {"type": "l2Book", "coin": "BTC"}
        if self.warm_pending:           # the warm-up answer is absurd: if it were measured, every test would see it
            self.warm_pending = False
            return {"time": LOCAL_MS + 10_000_000}
        skew = self.skews[self.calls]
        self.calls += 1
        if skew is None:
            raise OSError("HTTP 502")
        return {"time": LOCAL_MS - skew}

    def now(self) -> float:             # t0 and t1 identical → mid-RTT is exactly LOCAL_MS
        return LOCAL_MS / 1000

    async def sleep(self, s: float) -> None:
        self.sleeps.append(s)


async def _measure(ex: FakeExchange, **kw) -> float:
    pf = impl("src.trader.preflight")
    return await pf.measure_clock_skew_ms(post=ex.post, now=ex.now, sleep=ex.sleep, **kw)


async def test_returns_the_minimum_of_seven_samples() -> None:
    ex = FakeExchange([600, 450, 820, 230, 700, 510, 390])
    assert await _measure(ex) == pytest.approx(230)
    assert ex.calls == 7


async def test_sleeps_between_samples_not_after_the_last() -> None:
    pf = impl("src.trader.preflight")
    ex = FakeExchange([300] * 7)
    await _measure(ex)
    assert ex.sleeps == [pf.SKEW_GAP_S] * 7          # after the warm-up, then between the 7 samples


async def test_warm_up_request_is_never_measured() -> None:
    """I1 (Phase 5): the first request pays connection setup; it is sent but not used."""
    pf = impl("src.trader.preflight")
    ex = FakeExchange([300, 280, 310, 290, 305, 295, 300])
    m = await pf.measure_clock_skew(post=ex.post, now=ex.now, sleep=ex.sleep)
    assert m.skew_ms == pytest.approx(280) and (m.used, m.samples) == (7, 7)
    assert not ex.warm_pending and ex.calls == 7


async def test_without_warm_up_the_first_request_is_a_sample() -> None:
    ex = FakeExchange([300, 280, 310, 290, 305, 295, 300], warmup=False)
    assert await _measure(ex, warmup=False) == pytest.approx(280)


async def test_a_failed_warm_up_is_not_fatal() -> None:
    pf = impl("src.trader.preflight")
    ex = FakeExchange([300] * 7, warmup=False)
    state = {"first": True}

    async def post(body: dict) -> dict:
        if state["first"]:
            state["first"] = False
            raise OSError("connect timeout")
        return await ex.post(body)

    assert await pf.measure_clock_skew_ms(post=post, now=ex.now, sleep=ex.sleep) == pytest.approx(300)


async def test_measurement_reports_how_many_samples_were_used() -> None:
    """M7: preflight reports k/N, not N, when samples failed."""
    pf = impl("src.trader.preflight")
    ex = FakeExchange([None, 300, None, 250, None, 400, 380])
    m = await pf.measure_clock_skew(post=ex.post, now=ex.now, sleep=ex.sleep)
    assert (m.used, m.samples) == (4, 7) and m.skew_ms == pytest.approx(250)


async def test_e5_false_alarm_rate_is_below_one_percent() -> None:
    """H1: on the measured distribution, min-of-7 exceeds 500 ms in < 1 % of checks (single sample: ~43 %)."""
    pf = impl("src.trader.preflight")
    rng = random.Random(18)
    trials, bad = 10_000, 0
    for _ in range(trials):
        ex = FakeExchange([rng.choice(E5) for _ in range(pf.SKEW_SAMPLES)])
        if abs(await _measure(ex)) > pf.MAX_SKEW_MS:
            bad += 1
    assert bad / trials < 0.01
    assert sum(s > 500 for s in E5) / len(E5) > 0.4          # the problem the fix addresses


async def test_a_clock_500_ms_ahead_is_always_caught() -> None:
    """H2: a real +500 ms error on top of the E5 lag always fails the 500 ms check."""
    pf = impl("src.trader.preflight")
    rng = random.Random(500)
    for _ in range(2_000):
        ex = FakeExchange([rng.choice(E5) + 500 for _ in range(pf.SKEW_SAMPLES)])
        assert abs(await _measure(ex)) > pf.MAX_SKEW_MS


async def test_behind_the_exchange_is_masked_only_by_the_residual_lag() -> None:
    """M1 (Phase 5): behind the exchange, the residual lag (the min of the samples) hides part of the error, so
    it is caught only beyond 500 ms + residual. Documented limit (preflight docstring, specs/18 §3a)."""
    pf = impl("src.trader.preflight")
    rng = random.Random(800)
    worst = 500 + max(E5)                                   # beyond this, any draw of samples fails
    for _ in range(2_000):
        ex = FakeExchange([rng.choice(E5) - worst - 1 for _ in range(pf.SKEW_SAMPLES)])
        assert abs(await _measure(ex)) > pf.MAX_SKEW_MS
    caught = 0
    for _ in range(2_000):                                  # 1000 ms behind: caught in nearly every check
        ex = FakeExchange([rng.choice(E5) - 1000 for _ in range(pf.SKEW_SAMPLES)])
        caught += abs(await _measure(ex)) > pf.MAX_SKEW_MS
    assert caught / 2_000 > 0.99
    ex = FakeExchange([s - 600 for s in E5_BTC[:7]])        # min 176 - 600 = -424: inside ±500, passes (the limit)
    assert abs(await _measure(ex)) <= pf.MAX_SKEW_MS


async def test_fails_closed_with_fewer_than_four_good_samples() -> None:
    ex = FakeExchange([None, 300, None, 250, None, 400, None])
    with pytest.raises(RuntimeError, match="3/7"):
        await _measure(ex)


async def test_four_good_samples_are_enough() -> None:
    ex = FakeExchange([None, 300, None, 250, None, 400, 380])
    assert await _measure(ex) == pytest.approx(250)


async def test_a_reply_without_a_numeric_time_counts_as_a_failed_sample() -> None:
    ex = FakeExchange([300] * 7)

    bad = {"n": 0}

    async def post(body: dict) -> dict:
        bad["n"] += 1
        return {"levels": []} if bad["n"] <= 4 else {"time": LOCAL_MS - 300}

    pf = impl("src.trader.preflight")
    with pytest.raises(RuntimeError):
        await pf.measure_clock_skew_ms(post=post, now=ex.now, sleep=ex.sleep, warmup=False)
