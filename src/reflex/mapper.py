"""Deterministic, fail-safe mapping from ensemble means to the six judged fields (spec 01 §3, L4)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from specs.schemas import (
    AbstainReason,
    Direction,
    MapperThresholds,
    ReflexDecision,
    ReflexRaw,
    Regime,
    RiskState,
    SnapshotEnvelope,
    direction_argmax,
    direction_confidence,
)
from src.reflex.ensemble import EnsembleStats, _regime_argmax

EPS = 1e-9       # inclusive-side tolerance for every threshold comparison (02 §5.5)


def map_regime(p: dict[Regime, float], th: MapperThresholds) -> Regime:
    return Regime.CRISIS if p[Regime.CRISIS] >= th.crisis_p - EPS else _regime_argmax(p)


def map_setup_quality(probs: tuple[float, ...], th: MapperThresholds) -> int:
    for k in (3, 2, 1):
        if sum(probs[k:]) >= th.setup_quantile - EPS:
            return k
    return 0


def map_risk_state(p: dict[RiskState, float], th: MapperThresholds) -> RiskState:
    if p[RiskState.DANGER] >= th.danger_p - EPS:
        return RiskState.DANGER
    if p[RiskState.CAUTION] + p[RiskState.DANGER] >= th.caution_plus_danger_p - EPS:
        return RiskState.CAUTION
    return RiskState.SAFE


def abstain_reason(stats: EnsembleStats, th: MapperThresholds) -> AbstainReason | None:
    if stats.direction_consensus < th.min_direction_consensus - EPS:
        return AbstainReason.LOW_CONSENSUS
    if stats.direction_pmax_std > th.max_direction_pmax_std + EPS:
        return AbstainReason.UNSTABLE
    return None


def map_to_decision(stats: EnsembleStats, env: SnapshotEnvelope, *, decision_id: UUID, decision_ts: datetime,
                    model_id: str | None, th: MapperThresholds,
                    source: Literal["jev", "rule_baseline", "random_control"] = "jev") -> ReflexDecision:
    direction = dict(stats.direction)
    reason = abstain_reason(stats, th)
    raw = ReflexRaw(
        regime_probs=dict(stats.regime), direction_probs=direction,
        direction_confidence_vendor=min(max(stats.direction_conf_vendor, 0.0), 1.0),
        toxic_noul=stats.toxic_noul, setup_score=sum(i * p for i, p in enumerate(stats.setup)),
        setup_probs=list(stats.setup), risk_probs=dict(stats.risk),
        samples_requested=stats.samples_requested, samples_ok=stats.samples_ok,
        direction_disagreement=stats.direction_disagreement, direction_consensus=stats.direction_consensus,
        regime_disagreement=stats.regime_disagreement, direction_pmax_std=stats.direction_pmax_std,
        toxic_noul_std=stats.toxic_noul_std, abstain_reason=reason, latency_ms=stats.latency_ms,
        input_tokens=stats.input_tokens, state_tokens_measured=stats.state_tokens_measured,
    )
    return ReflexDecision(
        decision_id=decision_id, snapshot_id=env.snapshot_id, symbol=env.symbol, as_of_ts=env.as_of_ts,
        decision_ts=max(decision_ts, env.as_of_ts), source=source, model_id=model_id,
        regime=map_regime(dict(stats.regime), th),
        direction=Direction.FLAT if reason else direction_argmax(direction),
        confidence=direction_confidence(direction),
        toxic_flow=stats.toxic_noul >= th.toxic_noul - EPS,
        setup_quality=map_setup_quality(stats.setup, th),
        risk_state=map_risk_state(dict(stats.risk), th),
        raw=raw,
    )
