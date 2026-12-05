"""Offline Reflex adapters: deterministic mock transport, cache-only replay, rule baseline (Phase 4 request)."""

from __future__ import annotations

import json

from specs.schemas import Direction, FallbackReason, MapperThresholds, ReflexConfig
from tests.conftest import TYPICAL_SNAPSHOT, impl, make_envelope, snapshot_from


def _env(**px: int):
    d = json.loads(json.dumps(TYPICAL_SNAPSHOT))
    d["px"].update(px)
    return make_envelope(snapshot_from(d))


def _deps():
    return impl("src.common.clock").LiveClock(), impl("src.common.metrics").Metrics()


async def _mock_reflex(cache=None, seed: int = 0):
    jc, off, cache_mod = impl("src.reflex.jev_client"), impl("src.reflex.offline"), impl("src.reflex.cache")
    clock, metrics = _deps()
    r = jc.JevReflex(off.DeterministicMockClient(seed=seed), ReflexConfig(), MapperThresholds(),
                     cache or cache_mod.ResponseCache(None), clock, metrics)
    await r.calibrate_baseline()
    return r


def test_all_adapters_satisfy_the_reflex_protocol() -> None:
    proto, rb, off = impl("src.reflex.protocol"), impl("src.reflex.rule_baseline"), impl("src.reflex.offline")
    clock, _ = _deps()
    assert isinstance(rb.RuleBaselineReflex(clock=clock), proto.ReflexClient)
    replay = off.cached_replay_reflex(impl("src.reflex.cache").ResponseCache(None), ReflexConfig(),
                                      MapperThresholds(), clock)
    assert isinstance(replay, proto.ReflexClient)


async def test_mock_transport_runs_the_full_jev_path_deterministically() -> None:
    env = _env(r_1h_bp=120, r_4h_bp=200)
    a = await (await _mock_reflex()).decide(env)
    b = await (await _mock_reflex()).decide(env)
    assert a.source == "jev" and a.raw is not None and a.raw.samples_ok == 5
    assert a.raw.state_tokens_measured is not None and a.raw.state_tokens_measured <= 360
    assert a.model_dump(exclude={"decision_ts"}) == b.model_dump(exclude={"decision_ts"})


async def test_cache_replay_reproduces_live_decision_without_network() -> None:
    cache = impl("src.reflex.cache").ResponseCache(None)
    env = _env(r_1h_bp=120, r_4h_bp=200)
    live = await (await _mock_reflex(cache)).decide(env)
    clock, _ = _deps()
    replay = impl("src.reflex.offline").cached_replay_reflex(cache, ReflexConfig(), MapperThresholds(), clock)
    again = await replay.decide(env)
    assert again.direction is live.direction and again.raw.direction_probs == live.raw.direction_probs


async def test_cache_replay_holds_when_responses_are_missing() -> None:
    clock, _ = _deps()
    replay = impl("src.reflex.offline").cached_replay_reflex(impl("src.reflex.cache").ResponseCache(None),
                                                             ReflexConfig(), MapperThresholds(), clock)
    d = await replay.decide(_env())
    assert d.source == "fallback" and d.direction is Direction.FLAT
    assert d.fallback_reason in (FallbackReason.INSUFFICIENT_SAMPLES, FallbackReason.UNEXPECTED)


async def test_rule_baseline_is_deterministic_and_labelled() -> None:
    rb = impl("src.reflex.rule_baseline")
    clock, _ = _deps()
    r = rb.RuleBaselineReflex(clock=clock)
    up = await r.decide(_env(r_1h_bp=80, r_4h_bp=150, vs_ema50_bp=40))
    quiet = await r.decide(_env(r_1h_bp=5, r_4h_bp=-10))
    assert up.source == "rule_baseline" and up.direction is Direction.LONG
    assert quiet.direction is Direction.FLAT


async def test_persistent_cache_survives_reopen(tmp_path) -> None:
    cache_mod = impl("src.reflex.cache")
    env = _env(r_1h_bp=120, r_4h_bp=200)
    c1 = cache_mod.ResponseCache(tmp_path / "cache.sqlite3")
    await (await _mock_reflex(c1)).decide(env)
    c1.close()
    c2 = cache_mod.ResponseCache(tmp_path / "cache.sqlite3")
    key = (env.snapshot_id, "qset/1", "jev-1.14.0", 4)
    assert await c2.get(key) is not None
    c2.close()
