"""Gate 5 finding #3: clock skew is re-checked every 10 min (02 §7.1 "Clock" row), not only at preflight.

On the Gate 5 build a skewed clock at startup folded into the sticky "preflight" DEGRADED reason, so fixing the clock
(w32tm /resync) changed nothing until a restart, and a clock that drifted AFTER startup was never noticed.
"""

from __future__ import annotations

from typing import Any

import pytest

from specs.schemas import Mode
from tests.conftest import impl
from tests.unit.test_phase5_audit import _pipeline


class FakeMeasure:
    def __init__(self, *values: Any) -> None:
        self.values = list(values)

    async def __call__(self) -> float:
        v = self.values.pop(0)
        if isinstance(v, Exception):
            raise v
        return float(v)


def _monitor(p: Any, *values: Any):
    return impl("src.trader.clock_monitor").ClockSkewMonitor(FakeMeasure(*values), p)


async def test_large_skew_degrades_and_rechecks_soon() -> None:
    p = _pipeline()
    m = _monitor(p, 23_400.0)
    delay = await m.check_once()
    assert p.mode.mode is Mode.DEGRADED and "clock" in p.degraded_reasons
    assert delay == m.retry_s < m.interval_s


async def test_fixed_clock_clears_degraded_without_a_restart() -> None:
    p = _pipeline()
    m = _monitor(p, -23_400.0, 120.0)
    await m.check_once()
    delay = await m.check_once()
    assert p.mode.mode is Mode.PAPER_RUNNING and not p.degraded_reasons and delay == m.interval_s


async def test_drift_after_startup_is_detected() -> None:
    p = _pipeline()
    m = _monitor(p, 40.0, 900.0)
    await m.check_once()
    assert p.mode.mode is Mode.PAPER_RUNNING
    await m.check_once()
    assert p.mode.mode is Mode.DEGRADED


async def test_unmeasurable_skew_fails_closed() -> None:
    p = _pipeline()
    m = _monitor(p, OSError("network down"))
    assert await m.check_once() == m.retry_s
    assert "clock" in p.degraded_reasons


async def test_clock_recovery_does_not_clear_other_reasons() -> None:
    p = _pipeline()
    p.degrade("preflight", "data_dir")
    m = _monitor(p, 9_000.0, 10.0)
    await m.check_once()
    await m.check_once()
    assert p.mode.mode is Mode.DEGRADED and p.degraded_reasons == {"preflight"}


def test_preflight_clock_failure_maps_to_the_recoverable_clock_reason() -> None:
    pf = impl("src.trader.preflight")
    report = pf.PreflightReport((pf.Check("config", True, "ok", critical=True),
                                 pf.Check("clock_skew", False, "local - exchange = -23400 ms"),
                                 pf.Check("data_dir", False, "inside OneDrive")))
    p = _pipeline()
    pf.apply_preflight_warnings(p, report)
    assert p.degraded_reasons == {"clock", "preflight"}
    p.clear_degraded("clock", "resynced")
    assert p.degraded_reasons == {"preflight"} and p.mode.mode is Mode.DEGRADED


def test_clean_preflight_adds_no_reason() -> None:
    pf = impl("src.trader.preflight")
    p = _pipeline()
    pf.apply_preflight_warnings(p, pf.PreflightReport((pf.Check("clock_skew", True, "+3 ms"),)))
    assert p.mode.mode is Mode.PAPER_RUNNING and not p.degraded_reasons


@pytest.mark.parametrize("skew", [500.0, -500.0])
async def test_exactly_500_ms_is_still_ok(skew: float) -> None:
    p = _pipeline()
    await _monitor(p, skew).check_once()
    assert p.mode.mode is Mode.PAPER_RUNNING
