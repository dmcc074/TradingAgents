"""Shared test helpers.

RED/GREEN convention (specs/03_test_plan.md §2):
- Tests import Phase-4 modules lazily through ``impl("src....")``. While a module does not exist, the
  test FAILS with a clear "RED — not implemented yet" message (never a collection error, never a skip).
- Contract tests (``@pytest.mark.contract``) exercise ``specs/schemas.py`` and are GREEN at Gate 3.
"""

from __future__ import annotations

import hashlib
import importlib
import json
from datetime import datetime, timedelta, timezone
from types import ModuleType
from typing import Any
from uuid import UUID, uuid5, NAMESPACE_URL

import pytest

from specs.schemas import (
    AbstainReason,
    Direction,
    FallbackReason,
    ModelSnapshot,
    ReflexDecision,
    ReflexRaw,
    Regime,
    RiskState,
    SnapshotEnvelope,
    direction_argmax,
    direction_confidence,
)

UTC = timezone.utc
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)          # a 5-minute UTC boundary
MODEL_ID = "jev-1.14.0"


def impl(module: str) -> ModuleType:
    """Import a Phase-4 implementation module, or fail the test as RED if it does not exist yet."""
    try:
        return importlib.import_module(module)
    except ModuleNotFoundError as exc:
        missing = exc.name or ""
        if missing and (module == missing or module.startswith(missing + ".")):
            pytest.fail(f"RED — not implemented yet: {module} (Phase 4)", pytrace=False)
        raise


# ----------------------------------------------------------------------------- snapshots
TYPICAL_SNAPSHOT: dict[str, Any] = {
    "sess": "us",
    "px": {"r_5m_bp": -12, "r_1h_bp": 38, "r_4h_bp": 95, "vs_vwap_bp": 44, "vs_ema50_bp": 31, "ema20_slope": 4.1},
    "vol": {"rv_1h_pct": 41.2, "rv_24h_pct": 48.9, "rv_ratio": 0.84, "atr_bp": 28, "rng_pctl_30d": 0.62},
    "flow": {"spread_bp": 0.9, "obi": 0.18, "obi_d5m": -0.07, "depth_vs_7d": 1.05, "taker_buy": 0.47,
             "trades_z": 0.6, "vol_z": 0.9, "big_prints": 1},
    "deriv": {"fund_8h_bp": 1.1, "fund_z": 0.4, "oi_1h_pct": 0.8, "oi_24h_pct": 3.2, "basis_bp": 2},
    "pos": {"side": "flat", "upnl_r": 0.0, "bars_held": 0},
}

# Every field at its widest legal value: 521 chars, measured 371 Jev tokens → must never be sent.
MAX_WIDTH_SNAPSHOT: dict[str, Any] = {
    "sess": "asia",
    "px": {"r_5m_bp": -9999, "r_1h_bp": -9999, "r_4h_bp": -9999, "vs_vwap_bp": -9999, "vs_ema50_bp": -9999,
           "ema20_slope": -999.9},
    "vol": {"rv_1h_pct": 9999.9, "rv_24h_pct": 9999.9, "rv_ratio": 99.99, "atr_bp": 9999, "rng_pctl_30d": 0.99},
    "flow": {"spread_bp": 999.9, "obi": -0.99, "obi_d5m": -1.99, "depth_vs_7d": 99.99, "taker_buy": 0.99,
             "trades_z": -9.9, "vol_z": -9.9, "big_prints": 99},
    "deriv": {"fund_8h_bp": -999.9, "fund_z": -9.9, "oi_1h_pct": -999.9, "oi_24h_pct": -999.9, "basis_bp": -9999},
    "pos": {"side": "short", "upnl_r": -99.99, "bars_held": 9999},
}


def snapshot_from(d: dict[str, Any]) -> ModelSnapshot:
    return ModelSnapshot.model_validate_json(json.dumps(d))


def typical_snapshot() -> ModelSnapshot:
    return snapshot_from(TYPICAL_SNAPSHOT)


def canonical(snap: ModelSnapshot) -> str:
    """Reference canonical serialisation: compact JSON in schema field order, ASCII."""
    return json.dumps(snap.model_dump(mode="json"), separators=(",", ":"), ensure_ascii=True)


def default_feature_ts(as_of: datetime) -> tuple[dict[str, datetime], dict[str, datetime]]:
    event = {
        "book": as_of - timedelta(milliseconds=300),
        "trades": as_of - timedelta(seconds=1),
        "bar_5m": as_of - timedelta(milliseconds=1),
        "ctx": as_of - timedelta(seconds=10),
    }
    recv = {k: v + timedelta(milliseconds=150) for k, v in event.items()}
    return event, recv


def make_envelope(
    snapshot: ModelSnapshot | None = None,
    *,
    as_of: datetime = T0,
    built: datetime | None = None,
    feature_event_ts: dict[str, datetime] | None = None,
    feature_recv_ts: dict[str, datetime] | None = None,
    serialized: str | None = None,
    snapshot_id: str | None = None,
    symbol: str = "BTC",
) -> SnapshotEnvelope:
    snapshot = snapshot or typical_snapshot()
    built = built or as_of + timedelta(milliseconds=800)
    ser = serialized if serialized is not None else canonical(snapshot)
    sid = snapshot_id or hashlib.sha256(ser.encode("ascii")).hexdigest()
    ev, rv = default_feature_ts(as_of)
    return SnapshotEnvelope(
        snapshot_id=sid, symbol=symbol, as_of_ts=as_of, built_ts=built, weekend=False,
        model_snapshot=snapshot, serialized=ser,
        feature_event_ts=feature_event_ts if feature_event_ts is not None else ev,
        feature_recv_ts=feature_recv_ts if feature_recv_ts is not None else rv,
        max_staleness_ms=1000, data_gaps=0,
    )


# ----------------------------------------------------------------------------- decisions
def make_raw(
    direction_probs: dict[Direction, float] | None = None,
    *,
    abstain: AbstainReason | None = None,
    samples_requested: int = 5,
    samples_ok: int = 5,
    consensus: float = 1.0,
    disagreement: float = 0.0,
    pmax_std: float = 0.0,
    toxic_noul: float = 0.10,
    setup_probs: list[float] | None = None,
) -> ReflexRaw:
    dp = direction_probs or {Direction.LONG: 0.92, Direction.SHORT: 0.03, Direction.FLAT: 0.05}
    return ReflexRaw(
        regime_probs={Regime.TRENDING: 0.80, Regime.MEAN_REVERTING: 0.10, Regime.HIGH_VOL: 0.10, Regime.CRISIS: 0.0},
        direction_probs=dp,
        direction_confidence_vendor=direction_confidence(dp),
        toxic_noul=toxic_noul,
        setup_score=1.9,
        setup_probs=setup_probs or [0.05, 0.15, 0.65, 0.15],
        risk_probs={RiskState.SAFE: 0.85, RiskState.CAUTION: 0.10, RiskState.DANGER: 0.05},
        samples_requested=samples_requested, samples_ok=samples_ok,
        direction_disagreement=disagreement, direction_consensus=consensus, regime_disagreement=0.0,
        direction_pmax_std=pmax_std, toxic_noul_std=0.01, abstain_reason=abstain,
        latency_ms=180, input_tokens=5 * 970, state_tokens_measured=320,
    )


def decision_id(symbol: str = "BTC", as_of: datetime = T0) -> UUID:
    return uuid5(NAMESPACE_URL, f"{symbol}|{as_of.isoformat()}")


def make_decision(**overrides: Any) -> ReflexDecision:
    raw: ReflexRaw = overrides.pop("raw", None) or make_raw()
    env = make_envelope()
    fields: dict[str, Any] = dict(
        decision_id=decision_id(), snapshot_id=env.snapshot_id, symbol="BTC",
        as_of_ts=T0, decision_ts=T0 + timedelta(seconds=1), source="jev", model_id=MODEL_ID,
        regime=Regime.TRENDING,
        direction=Direction.FLAT if raw.abstain_reason else direction_argmax(raw.direction_probs),
        confidence=direction_confidence(raw.direction_probs),
        toxic_flow=False, setup_quality=2, risk_state=RiskState.SAFE, raw=raw,
    )
    fields.update(overrides)
    return ReflexDecision(**fields)


def make_fallback(reason: FallbackReason = FallbackReason.TIMEOUT, **overrides: Any) -> ReflexDecision:
    fields: dict[str, Any] = dict(
        decision_id=decision_id(), snapshot_id=make_envelope().snapshot_id, symbol="BTC",
        as_of_ts=T0, decision_ts=T0 + timedelta(seconds=2), source="fallback", model_id=MODEL_ID,
        fallback_reason=reason, regime=Regime.CRISIS, direction=Direction.FLAT, confidence=0.0,
        toxic_flow=True, setup_quality=0, risk_state=RiskState.DANGER, raw=None,
    )
    fields.update(overrides)
    return ReflexDecision(**fields)
