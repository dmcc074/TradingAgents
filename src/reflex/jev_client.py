"""Jev Reflex adapter (L4–L6, 02 §5.5, §7.1).

Five concurrent ``system_one`` calls with a pinned model, no SDK retries, 1.2 s per call and 1.5 s overall.
Every parsed sample is cached by SampleKey. ``decide`` never raises: any failure is the canonical HOLD.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from specs.schemas import FallbackReason, MapperThresholds, ReflexConfig, ReflexDecision, SnapshotEnvelope
from src.common.clock import Clock
from src.common.errors import MalformedReflexResponse
from src.common.ids import decision_id_for
from src.common.metrics import Metrics
from src.reflex.cache import ResponseCache
from src.reflex.ensemble import JevSample, aggregate, parse_sample
from src.reflex.fallback import fallback_decision
from src.reflex.mapper import map_to_decision
from src.reflex.questions import QUESTION_SET_VERSION, build_questions

log = logging.getLogger("ta.reflex")
BASELINE_STATE: dict[str, Any] = {"sess": "us"}     # near-empty state → question-only token baseline


def _classify(exc: BaseException) -> FallbackReason:
    try:
        from typesafe_sdk import (
            TypeSafeAPITimeoutError,
            TypeSafeAuthenticationError,
            TypeSafePermissionDeniedError,
            TypeSafeRateLimitError,
        )
    except ImportError:  # pragma: no cover
        return FallbackReason.UNEXPECTED
    if isinstance(exc, (TypeSafeAuthenticationError, TypeSafePermissionDeniedError)):
        return FallbackReason.AUTH
    if isinstance(exc, TypeSafeRateLimitError):
        return FallbackReason.RATE_LIMITED
    if isinstance(exc, (TypeSafeAPITimeoutError, TimeoutError, asyncio.TimeoutError)):
        return FallbackReason.TIMEOUT
    if isinstance(exc, MalformedReflexResponse):
        return FallbackReason.MALFORMED
    return FallbackReason.UNEXPECTED


class JevReflex:
    def __init__(self, client: Any, cfg: ReflexConfig, th: MapperThresholds, cache: ResponseCache, clock: Clock,
                 metrics: Metrics) -> None:
        self.client = client
        self.cfg = cfg
        self.th = th
        self.cache = cache
        self.clock = clock
        self.metrics = metrics
        self.baseline_tokens: int | None = None
        self._questions = build_questions()

    def _retry(self) -> Any:
        from typesafe_sdk import RetryPolicy

        return RetryPolicy(max_retries=0, timeout=self.cfg.per_call_timeout_s)

    async def _call(self, state: Any) -> tuple[Any, int]:
        t0 = time.perf_counter()
        resp = await self.client.system_one(state=state, questions=self._questions, model=self.cfg.model_id,
                                            retry=self._retry(), timeout=self.cfg.per_call_timeout_s)
        return resp, int((time.perf_counter() - t0) * 1000)

    async def calibrate_baseline(self) -> int:
        """Question-only token baseline for (model_id, qset); None-safe (measurement then reported as None)."""
        try:
            resp, _ = await asyncio.wait_for(self._call(BASELINE_STATE), timeout=max(self.cfg.budget_s, 5.0))
            self.baseline_tokens = int(resp.usage.input_tokens)
        except Exception as exc:  # noqa: BLE001
            log.warning("token baseline calibration failed: %r", exc)
            self.baseline_tokens = None
        return self.baseline_tokens  # type: ignore[return-value]

    async def decide(self, env: SnapshotEnvelope) -> ReflexDecision:
        did = decision_id_for(env.symbol, env.as_of_ts)
        try:
            return await self._decide(env, did)
        except Exception as exc:  # noqa: BLE001 - the Reflex boundary never raises
            log.exception("reflex failure → HOLD")
            self.metrics.incr("reflex.fallback", reason=_classify(exc).value)
            return fallback_decision(env, decision_id=did, decision_ts=self.clock.now(), reason=_classify(exc),
                                     model_id=self.cfg.model_id)

    def _fallback(self, env: SnapshotEnvelope, did: Any, reason: FallbackReason) -> ReflexDecision:
        self.metrics.incr("reflex.fallback", reason=reason.value)
        return fallback_decision(env, decision_id=did, decision_ts=self.clock.now(), reason=reason,
                                 model_id=self.cfg.model_id)

    async def _decide(self, env: SnapshotEnvelope, did: Any) -> ReflexDecision:
        state = json.loads(env.serialized)
        keys = [(env.snapshot_id, QUESTION_SET_VERSION, self.cfg.model_id, i) for i in range(self.cfg.k)]
        samples: dict[int, JevSample] = {}
        for i, key in enumerate(keys):
            hit = await self.cache.get(key)
            if hit is not None:
                samples[i] = hit
        pending = {asyncio.create_task(self._call(state)): i for i in range(self.cfg.k) if i not in samples}
        errors: list[BaseException] = []
        if pending:
            done, not_done = await asyncio.wait(pending, timeout=self.cfg.budget_s)
            for t in not_done:
                t.cancel()
            for t in done:
                idx = pending[t]
                exc = t.exception()
                if exc is not None:
                    errors.append(exc)
                    continue
                resp, latency = t.result()
                try:
                    sample = parse_sample(resp, latency)
                except MalformedReflexResponse as mexc:
                    errors.append(mexc)
                    continue
                samples[idx] = sample
                raw_json = resp.model_dump_json() if hasattr(resp, "model_dump_json") else json.dumps(str(resp))
                await self.cache.put(keys[idx], sample, raw_json)
            if not_done:
                errors.extend(TimeoutError("ensemble budget exceeded") for _ in not_done)
        self.metrics.observe("reflex.samples_ok", len(samples))
        if len(samples) < self.cfg.min_ok:
            if samples:
                return self._fallback(env, did, FallbackReason.INSUFFICIENT_SAMPLES)
            reasons = {_classify(e) for e in errors}
            for r in (FallbackReason.AUTH, FallbackReason.RATE_LIMITED, FallbackReason.MALFORMED):
                if r in reasons:
                    return self._fallback(env, did, r)
            if reasons == {FallbackReason.TIMEOUT}:
                return self._fallback(env, did, FallbackReason.TIMEOUT)
            return self._fallback(env, did, FallbackReason.INSUFFICIENT_SAMPLES)

        ordered = [samples[i] for i in sorted(samples)]
        measured: int | None = None
        if self.baseline_tokens is not None:
            measured = max(s.input_tokens for s in ordered) - self.baseline_tokens
            self.metrics.observe("reflex.state_tokens", measured)
            if measured > self.cfg.max_state_tokens:
                log.warning("measured state tokens %d > %d → HOLD", measured, self.cfg.max_state_tokens)
                return self._fallback(env, did, FallbackReason.TOKEN_BUDGET)
            measured = max(measured, 0)
        stats = aggregate(ordered, requested=self.cfg.k)
        stats = type(stats)(**{**stats.__dict__, "state_tokens_measured": measured})
        decision = map_to_decision(stats, env, decision_id=did, decision_ts=self.clock.now(),
                                   model_id=self.cfg.model_id, th=self.th)
        raw = decision.raw
        assert raw is not None
        self.metrics.observe("reflex.ensemble.direction_disagreement", raw.direction_disagreement)
        self.metrics.observe("reflex.ensemble.direction_consensus", raw.direction_consensus)
        self.metrics.observe("reflex.ensemble.regime_disagreement", raw.regime_disagreement)
        self.metrics.observe("reflex.ensemble.direction_pmax_std", raw.direction_pmax_std)
        self.metrics.observe("reflex.latency_ms", raw.latency_ms)
        if raw.abstain_reason is not None:
            self.metrics.incr("reflex.abstain", reason=raw.abstain_reason.value)
        return decision
