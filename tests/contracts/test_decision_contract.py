"""Contract: ReflexDecision — fallback, consensus abstention, pinned model, no price fields (L4, L7). GREEN at Gate 3."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pydantic import ValidationError

from specs.schemas import (
    AbstainReason,
    Direction,
    FallbackReason,
    ReflexDecision,
    Regime,
    direction_argmax,
    direction_confidence,
)
from tests.conftest import T0, make_decision, make_fallback, make_raw

pytestmark = pytest.mark.contract


def test_valid_jev_decision() -> None:
    d = make_decision()
    assert d.direction is Direction.LONG
    assert d.confidence == pytest.approx(0.88)


def test_confidence_formula_for_three_options() -> None:
    assert direction_confidence({Direction.LONG: 0.92, Direction.SHORT: 0.03, Direction.FLAT: 0.05}) == pytest.approx(0.88)
    # gate 'confidence > 0.80' ⇔ p_max > 0.8667 for n = 3
    assert direction_confidence({Direction.LONG: 13 / 15, Direction.SHORT: 1 / 15, Direction.FLAT: 1 / 15}) == pytest.approx(0.80)


def test_argmax_tie_breaks_to_flat() -> None:
    assert direction_argmax({Direction.LONG: 0.4, Direction.SHORT: 0.4, Direction.FLAT: 0.2}) is Direction.FLAT
    assert direction_argmax({Direction.LONG: 0.45, Direction.SHORT: 0.10, Direction.FLAT: 0.45}) is Direction.FLAT


# ----------------------------------------------------------------------------- consensus abstention (L4)
def test_abstained_decision_must_be_flat() -> None:
    raw = make_raw(abstain=AbstainReason.LOW_CONSENSUS, consensus=0.6, disagreement=0.6)
    assert make_decision(raw=raw).direction is Direction.FLAT
    with pytest.raises(ValidationError, match="abstained"):
        make_decision(raw=raw, direction=Direction.LONG)


def test_non_abstained_direction_must_equal_argmax() -> None:
    with pytest.raises(ValidationError, match="argmax"):
        make_decision(direction=Direction.SHORT)


def test_jev_decision_requires_exactly_five_samples_requested() -> None:
    with pytest.raises(ValidationError, match="5 samples"):
        make_decision(raw=make_raw(samples_requested=3, samples_ok=3))


def test_fewer_than_three_successful_samples_is_not_a_decision() -> None:
    with pytest.raises(ValidationError):
        make_raw(samples_ok=2)


def test_confidence_must_match_mean_direction_probs() -> None:
    with pytest.raises(ValidationError, match="confidence"):
        make_decision(confidence=0.95)


# ----------------------------------------------------------------------------- model pinning / causality
@pytest.mark.parametrize("model_id", ["jev-latest", "jev-preview", None])
def test_jev_decision_requires_pinned_model(model_id: str | None) -> None:
    with pytest.raises(ValidationError, match="pinned"):
        make_decision(model_id=model_id)


def test_decision_before_as_of_is_rejected() -> None:
    with pytest.raises(ValidationError, match="causality"):
        make_decision(decision_ts=T0 - timedelta(milliseconds=1))


# ----------------------------------------------------------------------------- fail-closed fallback
def test_canonical_fallback_is_valid() -> None:
    f = make_fallback(FallbackReason.INSUFFICIENT_SAMPLES)
    assert (f.direction, f.confidence, f.toxic_flow, f.setup_quality) == (Direction.FLAT, 0.0, True, 0)


@pytest.mark.parametrize(
    "override",
    [{"direction": Direction.LONG}, {"confidence": 0.5}, {"toxic_flow": False}, {"regime": Regime.TRENDING},
     {"fallback_reason": None}],
)
def test_non_canonical_fallback_is_rejected(override: dict) -> None:
    with pytest.raises(ValidationError, match="fail-closed|canonical"):
        make_fallback(**override)


# ----------------------------------------------------------------------------- SL/TP never from the model (L7)
def test_reflex_decision_has_no_price_or_size_fields() -> None:
    forbidden = {"stop_px", "tp_px", "stop", "take_profit", "stop_loss", "price", "entry_px", "qty", "size",
                 "notional", "leverage"}
    assert forbidden.isdisjoint(ReflexDecision.model_fields)


def test_model_cannot_smuggle_a_stop_into_the_decision() -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        make_decision(stop_px=99.0)
