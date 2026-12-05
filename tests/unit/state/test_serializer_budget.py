"""RED: canonical serializer + the 360-token state cap (02 L6, §5.4 serializer.py)."""

from __future__ import annotations

import hashlib
import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from specs.schemas import MAX_STATE_CHARS, MAX_STATE_TOKENS, ModelSnapshot, estimate_state_tokens
from tests.conftest import MAX_WIDTH_SNAPSHOT, TYPICAL_SNAPSHOT, canonical, impl, snapshot_from, typical_snapshot


def test_serialize_is_canonical_compact_schema_order() -> None:
    ser = impl("src.state.serializer")
    out = ser.serialize(typical_snapshot())
    assert out == canonical(typical_snapshot())
    assert " " not in out and out.startswith('{"sess":"us","px":{"r_5m_bp":-12')


def test_serialize_is_deterministic_and_hash_stable() -> None:
    ser = impl("src.state.serializer")
    a, b = ser.serialize(typical_snapshot()), ser.serialize(typical_snapshot())
    assert a == b
    assert ser.snapshot_id(a) == hashlib.sha256(a.encode("ascii")).hexdigest()


def test_estimate_tokens_matches_contract() -> None:
    ser = impl("src.state.serializer")
    for n in (1, 467, 503, 504, 505):
        assert ser.estimate_tokens("x" * n) == estimate_state_tokens(n)


def test_over_budget_snapshot_raises_and_is_never_returned() -> None:
    ser, errors = impl("src.state.serializer"), impl("src.common.errors")
    with pytest.raises(errors.TokenBudgetExceeded):
        ser.serialize(snapshot_from(MAX_WIDTH_SNAPSHOT))
    assert issubclass(errors.TokenBudgetExceeded, errors.SnapshotInvalid)


_bp = st.integers(min_value=-9999, max_value=9999)


def _dp(lo: float, hi: float, dp: int):
    return st.integers(min_value=int(lo * 10**dp), max_value=int(hi * 10**dp)).map(lambda v: v / 10**dp or 0.0)


snapshots = st.fixed_dictionaries({
    "sess": st.sampled_from(["asia", "eu", "us"]),
    "px": st.fixed_dictionaries({"r_5m_bp": _bp, "r_1h_bp": _bp, "r_4h_bp": _bp, "vs_vwap_bp": _bp,
                                 "vs_ema50_bp": _bp, "ema20_slope": _dp(-999.9, 999.9, 1)}),
    "vol": st.fixed_dictionaries({"rv_1h_pct": _dp(0, 9999.9, 1), "rv_24h_pct": _dp(0, 9999.9, 1),
                                  "rv_ratio": _dp(0, 99.99, 2), "atr_bp": st.integers(0, 9999),
                                  "rng_pctl_30d": _dp(0, 1, 2)}),
    "flow": st.fixed_dictionaries({"spread_bp": _dp(0, 999.9, 1), "obi": _dp(-1, 1, 2), "obi_d5m": _dp(-2, 2, 2),
                                   "depth_vs_7d": _dp(0, 99.99, 2), "taker_buy": _dp(0, 1, 2),
                                   "trades_z": _dp(-9.9, 9.9, 1), "vol_z": _dp(-9.9, 9.9, 1),
                                   "big_prints": st.integers(0, 99)}),
    "deriv": st.fixed_dictionaries({"fund_8h_bp": _dp(-999.9, 999.9, 1), "fund_z": _dp(-9.9, 9.9, 1),
                                    "oi_1h_pct": _dp(-999.9, 999.9, 1), "oi_24h_pct": _dp(-999.9, 999.9, 1),
                                    "basis_bp": _bp}),
    "pos": st.fixed_dictionaries({"side": st.sampled_from(["flat", "long", "short"]),
                                  "upnl_r": _dp(-99.99, 99.99, 2), "bars_held": st.integers(0, 9999)}),
})


@settings(max_examples=300)
@given(raw=snapshots)
def test_property_serializer_never_emits_more_than_360_tokens(raw: dict) -> None:
    """For ANY valid snapshot: either ≤ 504 chars (≤ 360 est. tokens) is returned, or TokenBudgetExceeded is raised."""
    ser, errors = impl("src.state.serializer"), impl("src.common.errors")
    snap = ModelSnapshot.model_validate_json(json.dumps(raw))
    try:
        out = ser.serialize(snap)
    except errors.TokenBudgetExceeded:
        assert len(canonical(snap)) > MAX_STATE_CHARS
        return
    assert len(out) <= MAX_STATE_CHARS
    assert estimate_state_tokens(len(out)) <= MAX_STATE_TOKENS


def test_typical_snapshot_dict_is_the_measured_fixture() -> None:
    assert len(json.dumps(TYPICAL_SNAPSHOT, separators=(",", ":"))) == 467
