"""RED: the tiered risk ladder — EVERY tier (02 L8).

3 % daily loss → flatten + halt until next 00:00 UTC
5 % drawdown   → step-down: caps × 0.5, quarter-Kelly → eighth-Kelly
10 % drawdown  → reduce-only + Brain escalation
15 % drawdown  → hard halt + armed KILL_SWITCH tripped
Boundaries are inclusive.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from specs.schemas import DrawdownTier, Mode, RiskLimits, Severity
from tests.conftest import UTC, impl

START = 10_000.0


def _dd(start: float = START):
    return impl("src.risk.circuit_breakers").DrawdownMonitor(RiskLimits(), starting_equity=start)


# ----------------------------------------------------------------------------- drawdown tiers
@pytest.mark.parametrize(
    ("equity", "tier"),
    [(10_000.0, DrawdownTier.NONE), (9_501.0, DrawdownTier.NONE), (9_500.0, DrawdownTier.STEP_DOWN),
     (9_001.0, DrawdownTier.STEP_DOWN), (9_000.0, DrawdownTier.REDUCE_ONLY), (8_501.0, DrawdownTier.REDUCE_ONLY),
     (8_500.0, DrawdownTier.HALT), (5_000.0, DrawdownTier.HALT)],
)
def test_drawdown_tier_boundaries_are_inclusive(equity: float, tier: DrawdownTier) -> None:
    assert _dd().update(equity) is tier


def test_drawdown_is_measured_from_the_high_water_mark() -> None:
    m = _dd()
    assert m.update(11_000.0) is DrawdownTier.NONE and m.hwm == 11_000.0
    assert m.update(10_450.0) is DrawdownTier.STEP_DOWN        # 5 % of 11 000


def test_step_down_clears_only_below_3_percent() -> None:
    m = _dd()
    assert m.update(9_500.0) is DrawdownTier.STEP_DOWN
    assert m.update(9_690.0) is DrawdownTier.STEP_DOWN          # 3.1 %: still stepped down (hysteresis)
    assert m.update(9_720.0) is DrawdownTier.NONE               # 2.8 %


def test_reduce_only_needs_operator_ack_and_recovery() -> None:
    m = _dd()
    assert m.update(9_000.0) is DrawdownTier.REDUCE_ONLY
    assert m.update(9_800.0) is DrawdownTier.REDUCE_ONLY        # no automatic release
    assert m.acknowledge_reduce_only() is True
    assert m.update(9_800.0) is DrawdownTier.NONE
    m2 = _dd()
    m2.update(9_000.0)
    m2.update(8_900.0)
    assert m2.acknowledge_reduce_only() is False                # still ≥ 10 % → ack refused


def test_halt_never_clears() -> None:
    m = _dd()
    assert m.update(8_500.0) is DrawdownTier.HALT
    assert m.update(12_000.0) is DrawdownTier.HALT
    assert m.acknowledge_reduce_only() is False


# ----------------------------------------------------------------------------- effective limits per tier
def test_none_tier_uses_quarter_kelly_and_full_caps() -> None:
    eff = impl("src.risk.limits").effective_limits(RiskLimits(), DrawdownTier.NONE)
    assert (eff.kelly_multiplier, eff.max_risk_per_trade, eff.max_symbol_notional_frac,
            eff.max_gross_notional_frac, eff.entries_allowed) == (0.25, 0.005, 1.0, 1.5, True)


def test_step_down_tier_halves_caps_and_uses_eighth_kelly() -> None:
    eff = impl("src.risk.limits").effective_limits(RiskLimits(), DrawdownTier.STEP_DOWN)
    assert eff.kelly_multiplier == 0.125
    assert (eff.max_risk_per_trade, eff.max_symbol_notional_frac, eff.max_gross_notional_frac) == (0.0025, 0.5, 0.75)
    assert eff.entries_allowed is True


@pytest.mark.parametrize("tier", [DrawdownTier.REDUCE_ONLY, DrawdownTier.HALT])
def test_reduce_only_and_halt_tiers_allow_no_entries(tier: DrawdownTier) -> None:
    assert impl("src.risk.limits").effective_limits(RiskLimits(), tier).entries_allowed is False


# ----------------------------------------------------------------------------- ladder actions
def _actions(prev: DrawdownTier, new: DrawdownTier, daily: bool = False):
    cb = impl("src.risk.circuit_breakers")
    return cb, cb.ladder_actions(prev, new, daily)


def test_step_down_action_is_a_warning_escalation_only() -> None:
    cb, acts = _actions(DrawdownTier.NONE, DrawdownTier.STEP_DOWN)
    assert acts == [cb.Escalate(kind="drawdown_step_down", severity=Severity.WARN)]


def test_reduce_only_enters_mode_and_escalates_to_brain() -> None:
    cb, acts = _actions(DrawdownTier.STEP_DOWN, DrawdownTier.REDUCE_ONLY)
    assert any(isinstance(a, cb.EnterMode) and a.mode is Mode.REDUCE_ONLY for a in acts)
    assert cb.Escalate(kind="brain_review_drawdown", severity=Severity.CRITICAL) in acts
    assert not any(isinstance(a, (cb.FlattenAll, cb.TripKillSwitch)) for a in acts)


def test_halt_flattens_trips_kill_switch_and_halts_in_that_order() -> None:
    cb, acts = _actions(DrawdownTier.REDUCE_ONLY, DrawdownTier.HALT)
    kinds = [type(a) for a in acts]
    assert kinds[:3] == [cb.FlattenAll, cb.TripKillSwitch, cb.EnterMode]
    assert acts[2].mode is Mode.HALTED
    assert cb.Escalate(kind="drawdown_halt", severity=Severity.CRITICAL) in acts


def test_jumping_straight_to_halt_still_trips_the_kill_switch() -> None:
    cb, acts = _actions(DrawdownTier.NONE, DrawdownTier.HALT)
    assert any(isinstance(a, cb.TripKillSwitch) for a in acts)


def test_no_tier_change_means_no_actions() -> None:
    _, acts = _actions(DrawdownTier.STEP_DOWN, DrawdownTier.STEP_DOWN)
    assert acts == []


# ----------------------------------------------------------------------------- 3 % daily loss
D1 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)


def _daily():
    return impl("src.risk.circuit_breakers").DailyLossMonitor(RiskLimits())


def test_daily_loss_boundary_is_inclusive_at_3_percent() -> None:
    m = _daily()
    assert m.update(10_000.0, D1) is False
    assert m.update(9_701.0, D1 + timedelta(hours=9)) is False       # 2.99 %
    assert m.update(9_700.0, D1 + timedelta(hours=10)) is True       # 3.00 %
    assert m.halted_until() == D1 + timedelta(days=1)


def test_daily_halt_releases_at_next_utc_midnight_with_new_day_start() -> None:
    m = _daily()
    m.update(10_000.0, D1)
    assert m.update(9_600.0, D1 + timedelta(hours=10)) is True
    assert m.update(9_650.0, D1 + timedelta(hours=23, minutes=59)) is True   # still halted today
    assert m.update(9_600.0, D1 + timedelta(days=1, seconds=5)) is False      # new day; day start = 9 600
    assert m.halted_until() is None
    assert m.update(9_312.0, D1 + timedelta(days=1, hours=1)) is True         # 3 % of 9 600


def test_daily_breach_actions_flatten_and_pause() -> None:
    cb, acts = _actions(DrawdownTier.NONE, DrawdownTier.NONE, daily=True)
    assert [type(a) for a in acts][:2] == [cb.FlattenAll, cb.EnterMode]
    assert acts[1].mode is Mode.PAUSED_DAILY
    assert cb.Escalate(kind="daily_loss_halt", severity=Severity.CRITICAL) in acts


# ----------------------------------------------------------------------------- kill switch (15 % tier)
def test_kill_switch_trip_is_atomic_idempotent_and_detected(tmp_path: Path) -> None:
    ks = impl("src.risk.kill_switch").KillSwitch(tmp_path / "KILL_SWITCH")
    ks.check_armed()
    assert ks.is_tripped() is False
    ks.trip("drawdown 15%")
    ks.trip("drawdown 15% (again)")
    assert ks.is_tripped() is True
    assert "drawdown 15%" in (tmp_path / "KILL_SWITCH").read_text(encoding="utf-8")


def test_kill_switch_requires_an_absolute_path() -> None:
    errors = impl("src.common.errors")
    with pytest.raises(errors.ConfigError):
        impl("src.risk.kill_switch").KillSwitch(Path("KILL_SWITCH"))


def test_kill_switch_not_armed_when_parent_missing(tmp_path: Path) -> None:
    errors = impl("src.common.errors")
    with pytest.raises(errors.KillSwitchError):
        impl("src.risk.kill_switch").KillSwitch(tmp_path / "missing" / "KILL_SWITCH").check_armed()


# ----------------------------------------------------------------------------- loss streaks (Phase 4 regression)
def test_loss_streak_pauses_then_releases_instead_of_deadlocking() -> None:
    cb = impl("src.risk.circuit_breakers")
    from specs.schemas import RiskState

    lim = RiskLimits()
    cd = cb.CooldownTracker(lim)
    t = D1
    for i in range(lim.consecutive_loss_pause_n):
        cd.on_trade_closed("BTC", -1.0, t + timedelta(minutes=i))
    end = t + timedelta(minutes=lim.consecutive_loss_pause_n - 1)
    assert cd.blocked("BTC", end + timedelta(minutes=lim.consecutive_loss_pause_min - 1))
    assert not cd.blocked("BTC", end + timedelta(minutes=lim.consecutive_loss_pause_min + 1))
    assert cd.consecutive_losses == 0
    assert cb.code_risk_state(DrawdownTier.NONE, 0.0, False, limits=RiskLimits()) is RiskState.SAFE
