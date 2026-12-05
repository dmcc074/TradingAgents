"""Pre-trade gates G0–G13 (spec 01 §5.2). Pure and ordered; the first failure wins."""

from __future__ import annotations

from dataclasses import dataclass, field

from specs.schemas import (
    Direction,
    DrawdownTier,
    GateResult,
    Mode,
    ReasonCode,
    ReflexDecision,
    Regime,
    RiskLimits,
    RiskState,
    StrategyConfig,
)
from src.risk.kelly import SizingResult

_RUNNING = frozenset({Mode.PAPER_RUNNING, Mode.LIVE_RUNNING})


@dataclass(frozen=True)
class GateContext:
    decision: ReflexDecision
    envelope_valid: bool
    mode: Mode
    kill_switch_tripped: bool
    strategy: StrategyConfig
    limits: RiskLimits
    dd_tier: DrawdownTier
    daily_halted: bool
    code_risk_state: RiskState
    position_open: bool
    cooldown_active: bool
    entries_today: int
    sizing: SizingResult
    spread_bp: float
    depth_l5_notional: float
    liquidation_buffer_ok: bool
    # Only "jev" may trade (G2). Offline replays may admit their control arm explicitly; never in LIVE.
    allowed_sources: frozenset[str] = field(default=frozenset({"jev"}))


def evaluate_gates(ctx: GateContext) -> GateResult:
    d, lim = ctx.decision, ctx.limits

    def fail(code: ReasonCode, detail: str = "", escalate: bool = False) -> GateResult:
        return GateResult(decision_id=d.decision_id, passed=False, reason=code, detail=detail, escalate=escalate)

    # G0 — process state
    if ctx.kill_switch_tripped:
        return fail(ReasonCode.G0_KILL_SWITCH)
    if ctx.mode is Mode.REDUCE_ONLY:
        return fail(ReasonCode.G0_REDUCE_ONLY)
    if ctx.mode not in _RUNNING:
        return fail(ReasonCode.G0_MODE, ctx.mode.value)
    # G1 — snapshot
    if not ctx.envelope_valid:
        return fail(ReasonCode.G1_SNAPSHOT_INVALID)
    # G2 — source
    if d.source not in ctx.allowed_sources:
        return fail(ReasonCode.G2_NON_JEV_SOURCE, d.source)
    # G3 — escalation (block + Brain review)
    if d.confidence < lim.escalation_confidence:
        return fail(ReasonCode.G3_ESCALATE_LOW_CONFIDENCE, f"confidence {d.confidence:.3f}", escalate=True)
    if d.regime is Regime.CRISIS:
        return fail(ReasonCode.G3_ESCALATE_CRISIS, escalate=True)
    # G4 — direction (L1: UK spot is long/flat)
    if d.direction is Direction.FLAT:
        return fail(ReasonCode.G4_FLAT)
    if d.direction is Direction.SHORT and not ctx.strategy.shorts_allowed:
        return fail(ReasonCode.G4_SHORT_NOT_ALLOWED)
    # G5–G8 — judged fields
    if not d.confidence > lim.confidence_gate:
        return fail(ReasonCode.G5_CONFIDENCE, f"confidence {d.confidence:.3f}")
    if d.setup_quality < lim.min_setup_quality:
        return fail(ReasonCode.G6_SETUP_QUALITY)
    if d.toxic_flow:
        return fail(ReasonCode.G7_TOXIC_FLOW)
    if d.risk_state is not RiskState.SAFE:
        return fail(ReasonCode.G8_RISK_STATE_MODEL, d.risk_state.value)
    if ctx.code_risk_state is not RiskState.SAFE:
        return fail(ReasonCode.G8_RISK_STATE_CODE, ctx.code_risk_state.value)
    # G9 — exposure / pacing
    if ctx.position_open:
        return fail(ReasonCode.G9_POSITION_OPEN)
    if ctx.cooldown_active:
        return fail(ReasonCode.G9_COOLDOWN)
    if ctx.entries_today >= lim.max_entries_per_day:
        return fail(ReasonCode.G9_MAX_ENTRIES)
    # G10 — L8 ladder
    if ctx.daily_halted:
        return fail(ReasonCode.G10_DAILY_LOSS)
    if ctx.dd_tier in (DrawdownTier.REDUCE_ONLY, DrawdownTier.HALT):
        return fail(ReasonCode.G10_DRAWDOWN, ctx.dd_tier.value)
    # G11/G12 — sizing
    if ctx.sizing.reject in (ReasonCode.G11_NOT_CALIBRATED, ReasonCode.G11_NO_EDGE):
        return fail(ctx.sizing.reject)
    if ctx.sizing.reject is ReasonCode.G12_SIZE_BELOW_MIN:
        return fail(ReasonCode.G12_SIZE_BELOW_MIN)
    if ctx.sizing.reject is not None:
        return fail(ctx.sizing.reject)
    if not ctx.liquidation_buffer_ok:
        return fail(ReasonCode.G12_LIQUIDATION_BUFFER)
    # G13 — market quality
    if ctx.spread_bp > lim.max_spread_bp:
        return fail(ReasonCode.G13_SPREAD, f"{ctx.spread_bp:.2f} bp")
    if ctx.depth_l5_notional < lim.min_depth_mult * ctx.sizing.notional:
        return fail(ReasonCode.G13_DEPTH)
    return GateResult(decision_id=d.decision_id, passed=True, reason=ReasonCode.PASSED)
