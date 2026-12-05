"""RED: 5-call ensemble — disagreement metric and consensus abstention (02 L4, §5.5 ensemble.py / mapper.py)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from specs.schemas import AbstainReason, Direction, MapperThresholds, Regime, RiskState
from tests.conftest import MODEL_ID, T0, decision_id, impl, make_envelope

L, S, F = "long", "short", "flat"


@pytest.mark.parametrize(
    ("argmaxes", "expected"),
    [([L] * 5, 0.0), ([L, L, L, L, F], 0.4), ([L, L, L, F, S], 0.7), ([L, L, S, S, F], 0.8), ([L], 0.0)],
)
def test_pairwise_argmax_disagreement(argmaxes: list[str], expected: float) -> None:
    ens = impl("src.reflex.ensemble")
    assert ens.pairwise_argmax_disagreement(argmaxes) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("argmaxes", "expected"),
    [([L] * 5, 1.0), ([L, L, L, L, F], 0.8), ([L, L, L, F, S], 0.6), ([L, L, F], 2 / 3), ([L, S, F, L, S], 0.4)],
)
def test_modal_consensus(argmaxes: list[str], expected: float) -> None:
    ens = impl("src.reflex.ensemble")
    assert ens.modal_consensus(argmaxes) == pytest.approx(expected)


def _sample(long: float, short: float, flat: float):
    ens = impl("src.reflex.ensemble")
    return ens.JevSample(
        regime={Regime.TRENDING: 0.8, Regime.MEAN_REVERTING: 0.1, Regime.HIGH_VOL: 0.1, Regime.CRISIS: 0.0},
        direction={Direction.LONG: long, Direction.SHORT: short, Direction.FLAT: flat},
        direction_conf_vendor=0.0, toxic_noul=0.1, setup=(0.05, 0.15, 0.65, 0.15),
        risk={RiskState.SAFE: 0.85, RiskState.CAUTION: 0.10, RiskState.DANGER: 0.05},
        input_tokens=970, latency_ms=150,
    )


def _decide(samples):
    ens, mapper = impl("src.reflex.ensemble"), impl("src.reflex.mapper")
    stats = ens.aggregate(samples, requested=5)
    return mapper.map_to_decision(stats, make_envelope(), decision_id=decision_id(),
                                  decision_ts=T0 + timedelta(seconds=1), model_id=MODEL_ID, th=MapperThresholds())


def test_unanimous_ensemble_trades_the_argmax() -> None:
    d = _decide([_sample(0.92, 0.03, 0.05)] * 5)
    assert d.direction is Direction.LONG and d.raw.abstain_reason is None
    assert d.raw.direction_consensus == 1.0 and d.raw.direction_disagreement == 0.0


def test_four_of_five_consensus_is_enough() -> None:
    samples = [_sample(0.50, 0.20, 0.30)] * 4 + [_sample(0.40, 0.15, 0.45)]   # one dissenting 'flat'
    d = _decide(samples)
    assert d.raw.direction_consensus == pytest.approx(0.8)
    assert d.raw.direction_disagreement == pytest.approx(0.4)
    assert d.raw.direction_pmax_std == pytest.approx(0.04)                    # population std of p_long
    assert d.direction is Direction.LONG and d.raw.abstain_reason is None


def test_three_of_five_consensus_abstains_to_hold() -> None:
    samples = [_sample(0.50, 0.20, 0.30)] * 3 + [_sample(0.40, 0.15, 0.45), _sample(0.40, 0.45, 0.15)]
    d = _decide(samples)
    assert d.raw.direction_consensus == pytest.approx(0.6)
    assert d.direction is Direction.FLAT
    assert d.raw.abstain_reason is AbstainReason.LOW_CONSENSUS
    assert d.source == "jev"                         # abstention is a model outcome, not a fallback


def test_unstable_probabilities_abstain_even_with_full_consensus() -> None:
    samples = [_sample(0.95, 0.02, 0.03)] * 4 + [_sample(0.55, 0.20, 0.25)]   # all 'long', p_long std = 0.16
    d = _decide(samples)
    assert d.raw.direction_consensus == 1.0
    assert d.direction is Direction.FLAT and d.raw.abstain_reason is AbstainReason.UNSTABLE


def test_aggregate_needs_at_least_three_samples() -> None:
    ens, errors = impl("src.reflex.ensemble"), impl("src.common.errors")
    with pytest.raises(errors.MalformedReflexResponse):
        ens.aggregate([_sample(0.9, 0.05, 0.05)] * 2, requested=5)


def test_means_are_element_wise_over_samples() -> None:
    d = _decide([_sample(0.90, 0.05, 0.05)] * 3 + [_sample(0.80, 0.10, 0.10)] * 2)
    assert d.raw.direction_probs[Direction.LONG] == pytest.approx(0.86)
    assert d.raw.samples_ok == 5 and d.raw.samples_requested == 5
