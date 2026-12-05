"""The canonical fail-closed HOLD (spec 01 §3)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from specs.schemas import Direction, FallbackReason, ReflexDecision, Regime, RiskState, SnapshotEnvelope


def fallback_decision(env: SnapshotEnvelope, *, decision_id: UUID, decision_ts: datetime, reason: FallbackReason,
                      model_id: str | None = None) -> ReflexDecision:
    return ReflexDecision(
        decision_id=decision_id, snapshot_id=env.snapshot_id, symbol=env.symbol, as_of_ts=env.as_of_ts,
        decision_ts=max(decision_ts, env.as_of_ts), source="fallback", model_id=model_id, fallback_reason=reason,
        regime=Regime.CRISIS, direction=Direction.FLAT, confidence=0.0, toxic_flow=True, setup_quality=0,
        risk_state=RiskState.DANGER, raw=None,
    )
