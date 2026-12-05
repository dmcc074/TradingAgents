"""FeatureSet → SnapshotEnvelope (spec 01 §4.1/§4.2): round, clip, serialize, causal check, hash."""

from __future__ import annotations

import json
from typing import Any

from specs.schemas import ModelSnapshot, SnapshotEnvelope
from src.common.clock import Clock
from src.common.errors import SnapshotInvalid
from src.state.causal import CausalGuard
from src.state.serializer import serialize, snapshot_id
from src.state.types import FeatureSet

# (block, field) → (decimals or None for int, lo, hi)
_NUMERIC: dict[tuple[str, str], tuple[int | None, float, float]] = {
    ("px", "r_5m_bp"): (None, -9999, 9999), ("px", "r_1h_bp"): (None, -9999, 9999),
    ("px", "r_4h_bp"): (None, -9999, 9999), ("px", "vs_vwap_bp"): (None, -9999, 9999),
    ("px", "vs_ema50_bp"): (None, -9999, 9999), ("px", "ema20_slope"): (1, -999.9, 999.9),
    ("vol", "rv_1h_pct"): (1, 0.0, 9999.9), ("vol", "rv_24h_pct"): (1, 0.0, 9999.9),
    ("vol", "rv_ratio"): (2, 0.0, 99.99), ("vol", "atr_bp"): (None, 0, 9999), ("vol", "rng_pctl_30d"): (2, 0.0, 1.0),
    ("flow", "spread_bp"): (1, 0.0, 999.9), ("flow", "obi"): (2, -1.0, 1.0), ("flow", "obi_d5m"): (2, -2.0, 2.0),
    ("flow", "depth_vs_7d"): (2, 0.0, 99.99), ("flow", "taker_buy"): (2, 0.0, 1.0),
    ("flow", "trades_z"): (1, -9.9, 9.9), ("flow", "vol_z"): (1, -9.9, 9.9), ("flow", "big_prints"): (None, 0, 99),
    ("deriv", "fund_8h_bp"): (1, -999.9, 999.9), ("deriv", "fund_z"): (1, -9.9, 9.9),
    ("deriv", "oi_1h_pct"): (1, -999.9, 999.9), ("deriv", "oi_24h_pct"): (1, -999.9, 999.9),
    ("deriv", "basis_bp"): (None, -9999, 9999),
    ("pos", "upnl_r"): (2, -99.99, 99.99), ("pos", "bars_held"): (None, 0, 9999),
}
_BLOCK_ORDER = ("px", "vol", "flow", "deriv", "pos")


def quantize(value: float, decimals: int | None, lo: float, hi: float) -> float | int:
    v = min(max(float(value), lo), hi)
    if decimals is None:
        return int(round(v))
    q = round(v, decimals) + 0.0          # + 0.0 normalises -0.0
    return min(max(q, lo), hi)


def snapshot_from_features(fs: FeatureSet) -> ModelSnapshot:
    blocks: dict[str, dict[str, Any]] = {b: {} for b in _BLOCK_ORDER}
    sess: str | None = None
    for fv in fs.values.values():
        path = fv.name.split(":", 1)[1]
        if path == "sess":
            sess = str(fv.value)
            continue
        block, field = path.split(".", 1)
        spec = _NUMERIC.get((block, field))
        blocks[block][field] = quantize(fv.value, *spec) if spec else fv.value  # type: ignore[arg-type]
    if sess is None:
        raise SnapshotInvalid("session feature missing")
    try:
        return ModelSnapshot.model_validate_json(json.dumps({"sess": sess, **blocks}))
    except ValueError as exc:
        raise SnapshotInvalid(f"snapshot does not validate: {exc}") from exc


class SnapshotBuilder:
    def __init__(self, guard: CausalGuard, clock: Clock) -> None:
        self.guard = guard
        self.clock = clock

    def build(self, fs: FeatureSet, *, data_gaps: int) -> SnapshotEnvelope:
        snap = snapshot_from_features(fs)
        ser = serialize(snap)                         # TokenBudgetExceeded ⊂ SnapshotInvalid
        built = self.clock.now()
        self.guard.check(fs, built_ts=built)          # CausalityViolation / SnapshotInvalid(stale)
        ages = [(fs.as_of_ts - fv.event_ts).total_seconds() * 1000 for fv in fs.values.values()
                if not fv.name.startswith(("pos:", "clock:"))]
        try:
            return SnapshotEnvelope(
                snapshot_id=snapshot_id(ser), symbol=fs.symbol, as_of_ts=fs.as_of_ts, built_ts=built,
                weekend=fs.as_of_ts.weekday() >= 5, model_snapshot=snap, serialized=ser,
                feature_event_ts={k: v.event_ts for k, v in fs.values.items()},
                feature_recv_ts={k: v.recv_ts for k, v in fs.values.items()},
                max_staleness_ms=int(max(ages, default=0)), data_gaps=data_gaps,
            )
        except ValueError as exc:
            raise SnapshotInvalid(f"envelope rejected: {exc}") from exc
