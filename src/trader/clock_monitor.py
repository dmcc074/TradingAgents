"""Periodic clock-skew check (02 §7.1 "Clock" row): > 500 ms vs. the exchange → DEGRADED reason "clock".

Bars close on the local clock but carry exchange timestamps. A clock running AHEAD closes bars before the exchange's
last trades arrive (they are dropped as late); one running BEHIND delays every decision. The check repeats every
``interval_s`` while healthy and every ``retry_s`` while degraded, so fixing the clock (``w32tm /resync`` /
``chronyc makestep``) clears the reason without a restart. An unmeasurable skew counts as bad (fail closed).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Awaitable, Callable

if TYPE_CHECKING:  # pragma: no cover
    from src.trader.loop import DecisionPipeline

log = logging.getLogger("ta.clock")
MAX_SKEW_MS = 500.0
REASON = "clock"


class ClockSkewMonitor:
    def __init__(self, measure: Callable[[], Awaitable[float]], pipeline: "DecisionPipeline", *,
                 max_skew_ms: float = MAX_SKEW_MS, interval_s: float = 600.0, retry_s: float = 60.0) -> None:
        self.measure = measure
        self.pipeline = pipeline
        self.max_skew_ms = max_skew_ms
        self.interval_s = interval_s
        self.retry_s = retry_s
        self.last_skew_ms: float | None = None

    async def check_once(self) -> float:
        """Measure, update the "clock" DEGRADED reason, and return the delay until the next check."""
        try:
            skew = await self.measure()
        except Exception as exc:  # noqa: BLE001 - any failure means "skew unknown" → fail closed
            self.last_skew_ms = None
            log.warning("clock skew could not be measured: %r", exc)
            self.pipeline.degrade(REASON, f"skew unknown ({exc!r})")
            return self.retry_s
        self.last_skew_ms = skew
        if abs(skew) > self.max_skew_ms:
            log.warning("clock skew %+.0f ms exceeds ±%.0f ms: DEGRADED until resynced", skew, self.max_skew_ms)
            self.pipeline.degrade(REASON, f"local - exchange = {skew:+.0f} ms")
            return self.retry_s
        if REASON in self.pipeline.degraded_reasons:
            log.info("clock skew back to %+.0f ms", skew)
            self.pipeline.clear_degraded(REASON, f"clock resynced ({skew:+.0f} ms)")
        return self.interval_s

    async def run(self, stop: asyncio.Event, *, first_delay_s: float | None = None) -> None:
        delay = self.interval_s if first_delay_s is None else first_delay_s
        while True:
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
                return
            except asyncio.TimeoutError:
                pass
            delay = await self.check_once()
