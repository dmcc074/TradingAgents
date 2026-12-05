"""Contract: snapshot + envelope — causal timestamps and the 360-token cap (spec 01 §4, 02 L6). GREEN at Gate 3."""

from __future__ import annotations

import json
import math
from datetime import timedelta

import pytest
from pydantic import ValidationError

from specs.schemas import (
    MAX_STATE_CHARS,
    MAX_STATE_TOKENS,
    ModelSnapshot,
    estimate_state_tokens,
)
from tests.conftest import (
    MAX_WIDTH_SNAPSHOT,
    T0,
    TYPICAL_SNAPSHOT,
    canonical,
    default_feature_ts,
    make_envelope,
    snapshot_from,
    typical_snapshot,
)

pytestmark = pytest.mark.contract


# ----------------------------------------------------------------------------- token budget (L6)
def test_budget_constants_are_consistent() -> None:
    assert MAX_STATE_TOKENS == 360
    assert MAX_STATE_CHARS == 504
    assert estimate_state_tokens(MAX_STATE_CHARS) == MAX_STATE_TOKENS        # exactly at the cap
    assert estimate_state_tokens(MAX_STATE_CHARS + 1) > MAX_STATE_TOKENS     # one char over → over budget
    assert estimate_state_tokens(467) == math.ceil(467 / 1.4)


def test_typical_snapshot_fits_budget_with_headroom() -> None:
    ser = canonical(typical_snapshot())
    assert len(ser) == 467                       # measured live: 320 Jev state tokens
    assert estimate_state_tokens(len(ser)) <= MAX_STATE_TOKENS


def test_max_width_snapshot_is_valid_but_over_budget() -> None:
    snap = snapshot_from(MAX_WIDTH_SNAPSHOT)     # legal field values ...
    ser = canonical(snap)
    assert len(ser) > MAX_STATE_CHARS            # ... but must never be sent (measured 371 tokens)
    with pytest.raises(ValidationError, match="504|360|max_length"):
        make_envelope(snap)


def test_envelope_rejects_serialized_over_504_chars() -> None:
    padded = canonical(typical_snapshot()) + " " * (MAX_STATE_CHARS + 1 - len(canonical(typical_snapshot())))
    with pytest.raises(ValidationError):
        make_envelope(serialized=padded)


def _property_names(schema: dict) -> set[str]:
    names: set[str] = set(schema.get("properties", {}))
    for sub in schema.get("$defs", {}).values():
        names |= set(sub.get("properties", {}))
    return names


def test_model_snapshot_contains_no_symbol_time_or_price_fields() -> None:
    names = _property_names(ModelSnapshot.model_json_schema())
    assert len(names) > 20
    for name in names:
        for forbidden in ("symbol", "ts", "time", "as_of", "price", "px_abs", "mid", "close", "open", "high", "low"):
            assert forbidden not in name.split("_"), f"{name!r} leaks absolute {forbidden!r} into the model state"


def test_snapshot_precision_is_enforced() -> None:
    bad = json.loads(json.dumps(TYPICAL_SNAPSHOT))
    bad["px"]["ema20_slope"] = 4.15              # declared 1 dp
    with pytest.raises(ValidationError, match="decimal"):
        snapshot_from(bad)


def test_snapshot_rejects_negative_zero_and_nan() -> None:
    neg0 = json.loads(json.dumps(TYPICAL_SNAPSHOT))
    neg0["pos"]["upnl_r"] = -0.0
    with pytest.raises(ValidationError, match="negative zero"):
        snapshot_from(neg0)
    with pytest.raises(ValidationError):
        ModelSnapshot.model_validate_json(json.dumps(TYPICAL_SNAPSHOT).replace("41.2", "NaN"))


def test_snapshot_rejects_unknown_keys() -> None:
    extra = json.loads(json.dumps(TYPICAL_SNAPSHOT))
    extra["px"]["r_24h_bp"] = 5
    with pytest.raises(ValidationError):
        snapshot_from(extra)


# ----------------------------------------------------------------------------- causal timestamps (spec 01 §4.3)
def test_valid_envelope_passes() -> None:
    env = make_envelope()
    assert env.as_of_ts == T0


def test_feature_event_after_as_of_is_rejected() -> None:
    ev, rv = default_feature_ts(T0)
    ev["book"] = T0 + timedelta(microseconds=1)  # one microsecond of lookahead
    rv["book"] = ev["book"]
    with pytest.raises(ValidationError, match="causality"):
        make_envelope(feature_event_ts=ev, feature_recv_ts=rv)


def test_feature_event_exactly_at_as_of_is_allowed() -> None:
    ev, rv = default_feature_ts(T0)
    ev["book"] = T0
    rv["book"] = T0 + timedelta(milliseconds=50)
    make_envelope(feature_event_ts=ev, feature_recv_ts=rv)


def test_feature_received_after_built_is_rejected() -> None:
    ev, rv = default_feature_ts(T0)
    rv["ctx"] = T0 + timedelta(seconds=5)        # built_ts is T0 + 0.8 s
    with pytest.raises(ValidationError, match="recv_ts"):
        make_envelope(feature_event_ts=ev, feature_recv_ts=rv)


def test_built_before_as_of_is_rejected() -> None:
    with pytest.raises(ValidationError, match="built_ts"):
        make_envelope(built=T0 - timedelta(milliseconds=1))


@pytest.mark.parametrize("offset", [timedelta(seconds=1), timedelta(minutes=1), timedelta(microseconds=1)])
def test_as_of_must_be_a_5m_boundary(offset: timedelta) -> None:
    with pytest.raises(ValidationError, match="5-minute"):
        make_envelope(as_of=T0 + offset)


def test_feature_timestamp_key_sets_must_match() -> None:
    ev, rv = default_feature_ts(T0)
    rv.pop("ctx")
    with pytest.raises(ValidationError, match="keys differ"):
        make_envelope(feature_event_ts=ev, feature_recv_ts=rv)


def test_snapshot_id_must_be_sha256_of_serialized() -> None:
    with pytest.raises(ValidationError, match="sha256"):
        make_envelope(snapshot_id="0" * 64)
