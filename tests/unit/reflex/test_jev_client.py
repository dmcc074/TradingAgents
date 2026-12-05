"""RED: JevReflex — 5 concurrent calls, 1.5 s budget, never raises, 360-token runtime check (02 L4/L6, §7.1)."""

from __future__ import annotations

import time

import pytest
from typesafe_sdk import TypeSafeAPIConnectionError

from specs.schemas import AbstainReason, Direction, FallbackReason, MapperThresholds, ReflexConfig
from tests.conftest import impl, make_envelope
from tests.unit.reflex.fakes import QUESTION_BASELINE_TOKENS, FakeTypeSafe, make_response

GOOD = make_response({"long": 0.92, "short": 0.03, "flat": 0.05})


async def _reflex(fake: FakeTypeSafe):
    jc = impl("src.reflex.jev_client")
    cache = impl("src.reflex.cache").ResponseCache(None)            # in-memory
    clock = impl("src.common.clock").LiveClock()
    metrics = impl("src.common.metrics").Metrics()
    r = jc.JevReflex(fake, ReflexConfig(), MapperThresholds(), cache, clock, metrics)
    assert await r.calibrate_baseline() == QUESTION_BASELINE_TOKENS
    return r


async def test_issues_exactly_five_concurrent_pinned_calls_without_sdk_retries() -> None:
    fake = FakeTypeSafe(lambda i: (0.05, GOOD))
    d = await (await _reflex(fake)).decide(make_envelope())
    assert len(fake.calls) == 5 and fake.max_in_flight == 5
    assert all(c["model"] == "jev-1.14.0" for c in fake.calls)
    assert all(c["retry"] is not None and c["retry"].max_retries == 0 for c in fake.calls)
    assert d.source == "jev" and d.direction is Direction.LONG and d.raw.samples_ok == 5


async def test_sends_exactly_the_serialized_snapshot_as_state() -> None:
    import json
    fake = FakeTypeSafe(lambda i: (0.0, GOOD))
    env = make_envelope()
    await (await _reflex(fake)).decide(env)
    assert all(c["state"] == json.loads(env.serialized) for c in fake.calls)


async def test_low_consensus_ensemble_holds() -> None:
    dissent = {3: make_response({"long": 0.40, "short": 0.15, "flat": 0.45}),
               4: make_response({"long": 0.40, "short": 0.45, "flat": 0.15})}
    base = make_response({"long": 0.50, "short": 0.20, "flat": 0.30})
    fake = FakeTypeSafe(lambda i: (0.0, dissent.get(i, base)))
    d = await (await _reflex(fake)).decide(make_envelope())
    assert d.direction is Direction.FLAT and d.raw.abstain_reason is AbstainReason.LOW_CONSENSUS
    assert d.raw.direction_disagreement == pytest.approx(0.7)


async def test_fewer_than_three_answers_within_budget_falls_back() -> None:
    fake = FakeTypeSafe(lambda i: (0.01, GOOD) if i < 2 else (5.0, GOOD))   # 3 calls blow the 1.5 s budget
    t0 = time.perf_counter()
    d = await (await _reflex(fake)).decide(make_envelope())
    assert time.perf_counter() - t0 < 2.0
    assert d.source == "fallback" and d.fallback_reason is FallbackReason.INSUFFICIENT_SAMPLES


async def test_three_answers_within_budget_is_a_decision() -> None:
    fake = FakeTypeSafe(lambda i: (0.01, GOOD) if i < 3 else (5.0, GOOD))
    d = await (await _reflex(fake)).decide(make_envelope())
    assert d.source == "jev" and d.raw.samples_ok == 3 and d.raw.samples_requested == 5


async def test_sdk_errors_never_propagate() -> None:
    fake = FakeTypeSafe(lambda i: TypeSafeAPIConnectionError("boom"))
    d = await (await _reflex(fake)).decide(make_envelope())
    assert d.source == "fallback" and d.direction is Direction.FLAT


async def test_measured_state_tokens_over_360_fail_closed() -> None:
    over = make_response({"long": 0.92, "short": 0.03, "flat": 0.05}, input_tokens=QUESTION_BASELINE_TOKENS + 361)
    fake = FakeTypeSafe(lambda i: (0.0, over))
    d = await (await _reflex(fake)).decide(make_envelope())
    assert d.source == "fallback" and d.fallback_reason is FallbackReason.TOKEN_BUDGET


async def test_measured_state_tokens_at_360_are_accepted() -> None:
    at = make_response({"long": 0.92, "short": 0.03, "flat": 0.05}, input_tokens=QUESTION_BASELINE_TOKENS + 360)
    d = await (await _reflex(FakeTypeSafe(lambda i: (0.0, at)))).decide(make_envelope())
    assert d.source == "jev" and d.raw.state_tokens_measured == 360


async def test_every_sample_is_cached_by_sample_key() -> None:
    jc = impl("src.reflex.jev_client")
    cache = impl("src.reflex.cache").ResponseCache(None)
    r = jc.JevReflex(FakeTypeSafe(lambda i: (0.0, GOOD)), ReflexConfig(), MapperThresholds(), cache,
                     impl("src.common.clock").LiveClock(), impl("src.common.metrics").Metrics())
    await r.calibrate_baseline()
    env = make_envelope()
    await r.decide(env)
    for idx in range(5):
        assert await cache.get((env.snapshot_id, "qset/1", "jev-1.14.0", idx)) is not None
