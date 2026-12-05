"""RED: pre-trade gates G0–G13 (spec 01 §5.2) incl. UK spot long/flat (L1) and ladder tiers (L8)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from specs.schemas import (
    AbstainReason,
    Direction,
    DrawdownTier,
    Mode,
    ReasonCode,
    Regime,
    RiskLimits,
    RiskState,
    StrategyConfig,
)
from tests.conftest import impl, make_decision, make_fallback, make_raw

SHORT_RAW = make_raw({Direction.LONG: 0.03, Direction.SHORT: 0.92, Direction.FLAT: 0.05})


def _ctx(**over: Any):
    gates, kelly = impl("src.risk.gates"), impl("src.risk.kelly")
    base = gates.GateContext(
        decision=make_decision(), envelope_valid=True, mode=Mode.PAPER_RUNNING, kill_switch_tripped=False,
        strategy=StrategyConfig(), limits=RiskLimits(), dd_tier=DrawdownTier.NONE, daily_halted=False,
        code_risk_state=RiskState.SAFE, position_open=False, cooldown_active=False, entries_today=0,
        sizing=kelly.SizingResult(risk_frac=0.005, notional=9_433.9, qty=94.339, reject=None),
        spread_bp=1.0, depth_l5_notional=100_000.0, liquidation_buffer_ok=True,
    )
    return replace(base, **over)


def _gate(**over: Any):
    return impl("src.risk.gates").evaluate_gates(_ctx(**over))


def test_all_gates_pass_for_a_clean_long() -> None:
    r = _gate()
    assert r.passed and r.reason is ReasonCode.PASSED


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"kill_switch_tripped": True}, ReasonCode.G0_KILL_SWITCH),
        ({"mode": Mode.REDUCE_ONLY}, ReasonCode.G0_REDUCE_ONLY),
        ({"mode": Mode.DEGRADED}, ReasonCode.G0_MODE),
        ({"mode": Mode.PAUSED_DAILY}, ReasonCode.G0_MODE),
        ({"envelope_valid": False}, ReasonCode.G1_SNAPSHOT_INVALID),
        ({"decision": make_fallback()}, ReasonCode.G2_NON_JEV_SOURCE),
        ({"decision": make_decision(regime=Regime.CRISIS)}, ReasonCode.G3_ESCALATE_CRISIS),
    ],
)
def test_early_gates(over: dict, reason: ReasonCode) -> None:
    r = _gate(**over)
    assert not r.passed and r.reason is reason


def test_low_confidence_blocks_and_escalates() -> None:
    raw = make_raw({Direction.LONG: 0.70, Direction.SHORT: 0.10, Direction.FLAT: 0.20})   # conf 0.55
    r = _gate(decision=make_decision(raw=raw))
    assert r.reason is ReasonCode.G3_ESCALATE_LOW_CONFIDENCE and r.escalate


def test_crisis_escalates() -> None:
    assert _gate(decision=make_decision(regime=Regime.CRISIS)).escalate


def test_abstained_hold_is_flat() -> None:
    raw = make_raw({Direction.LONG: 0.92, Direction.SHORT: 0.03, Direction.FLAT: 0.05},
                   abstain=AbstainReason.LOW_CONSENSUS, consensus=0.6, disagreement=0.7)
    assert _gate(decision=make_decision(raw=raw)).reason is ReasonCode.G4_FLAT


def test_short_is_blocked_on_uk_spot_by_default() -> None:
    r = _gate(decision=make_decision(raw=SHORT_RAW))
    assert r.reason is ReasonCode.G4_SHORT_NOT_ALLOWED


def test_short_allowed_only_with_flag_and_perps_profile() -> None:
    r = _gate(decision=make_decision(raw=SHORT_RAW),
              strategy=StrategyConfig(cost_profile="perps", allow_short_perps=True))
    assert r.passed


def test_confidence_gate_is_strictly_greater_than_080() -> None:
    p = 13 / 15                                               # conf exactly 0.80
    raw = make_raw({Direction.LONG: p, Direction.SHORT: (1 - p) / 2, Direction.FLAT: (1 - p) / 2})
    assert _gate(decision=make_decision(raw=raw)).reason is ReasonCode.G5_CONFIDENCE


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"decision": make_decision(setup_quality=1)}, ReasonCode.G6_SETUP_QUALITY),
        ({"decision": make_decision(toxic_flow=True)}, ReasonCode.G7_TOXIC_FLOW),
        ({"decision": make_decision(risk_state=RiskState.CAUTION)}, ReasonCode.G8_RISK_STATE_MODEL),
        ({"code_risk_state": RiskState.CAUTION}, ReasonCode.G8_RISK_STATE_CODE),
        ({"position_open": True}, ReasonCode.G9_POSITION_OPEN),
        ({"cooldown_active": True}, ReasonCode.G9_COOLDOWN),
        ({"entries_today": 12}, ReasonCode.G9_MAX_ENTRIES),
        ({"daily_halted": True}, ReasonCode.G10_DAILY_LOSS),
        ({"dd_tier": DrawdownTier.REDUCE_ONLY}, ReasonCode.G10_DRAWDOWN),
        ({"dd_tier": DrawdownTier.HALT}, ReasonCode.G10_DRAWDOWN),
        ({"liquidation_buffer_ok": False}, ReasonCode.G12_LIQUIDATION_BUFFER),
        ({"spread_bp": 3.1}, ReasonCode.G13_SPREAD),
        ({"depth_l5_notional": 40_000.0}, ReasonCode.G13_DEPTH),     # < 5 × 9 433.9
    ],
)
def test_later_gates(over: dict, reason: ReasonCode) -> None:
    r = _gate(**over)
    assert not r.passed and r.reason is reason


def test_step_down_tier_still_allows_entries() -> None:
    assert _gate(dd_tier=DrawdownTier.STEP_DOWN).passed


@pytest.mark.parametrize("reject", [ReasonCode.G11_NO_EDGE, ReasonCode.G11_NOT_CALIBRATED, ReasonCode.G12_SIZE_BELOW_MIN])
def test_sizing_rejections_propagate(reject: ReasonCode) -> None:
    kelly = impl("src.risk.kelly")
    r = _gate(sizing=kelly.SizingResult(risk_frac=0.0, notional=0.0, qty=0.0, reject=reject))
    assert r.reason is reject


def test_first_failure_wins() -> None:
    r = _gate(kill_switch_tripped=True, spread_bp=50.0, decision=make_decision(toxic_flow=True))
    assert r.reason is ReasonCode.G0_KILL_SWITCH
