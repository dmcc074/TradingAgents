"""RED: deterministic, fail-safe question→field mapping (spec 01 §3 table)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from specs.schemas import Direction, MapperThresholds, Regime, RiskState
from tests.conftest import MODEL_ID, T0, decision_id, impl, make_envelope


def _decide(*, regime=None, toxic=0.1, setup=(0.05, 0.15, 0.65, 0.15), risk=None, direction=(0.92, 0.03, 0.05)):
    ens, mapper = impl("src.reflex.ensemble"), impl("src.reflex.mapper")
    s = ens.JevSample(
        regime=regime or {Regime.TRENDING: 0.8, Regime.MEAN_REVERTING: 0.1, Regime.HIGH_VOL: 0.1, Regime.CRISIS: 0.0},
        direction=dict(zip((Direction.LONG, Direction.SHORT, Direction.FLAT), direction)),
        direction_conf_vendor=0.0, toxic_noul=toxic, setup=setup,
        risk=risk or {RiskState.SAFE: 0.85, RiskState.CAUTION: 0.10, RiskState.DANGER: 0.05},
        input_tokens=970, latency_ms=100,
    )
    stats = ens.aggregate([s] * 5, requested=5)
    return mapper.map_to_decision(stats, make_envelope(), decision_id=decision_id(),
                                  decision_ts=T0 + timedelta(seconds=1), model_id=MODEL_ID, th=MapperThresholds())


def test_crisis_overrides_argmax_at_25_percent() -> None:
    reg = {Regime.TRENDING: 0.55, Regime.MEAN_REVERTING: 0.10, Regime.HIGH_VOL: 0.10, Regime.CRISIS: 0.25}
    assert _decide(regime=reg).regime is Regime.CRISIS
    reg2 = {Regime.TRENDING: 0.56, Regime.MEAN_REVERTING: 0.10, Regime.HIGH_VOL: 0.10, Regime.CRISIS: 0.24}
    assert _decide(regime=reg2).regime is Regime.TRENDING


@pytest.mark.parametrize(("noul", "toxic"), [(0.29, False), (0.30, True), (0.5, True)])
def test_toxic_flow_threshold_counts_uncertainty_as_toxic(noul: float, toxic: bool) -> None:
    assert _decide(toxic=noul).toxic_flow is toxic


@pytest.mark.parametrize(
    ("probs", "quality"),
    [((0.10, 0.20, 0.40, 0.30), 2), ((0.05, 0.15, 0.20, 0.60), 3), ((0.10, 0.35, 0.40, 0.15), 1),
     ((0.50, 0.30, 0.15, 0.05), 0)],
)
def test_setup_quality_is_the_conservative_60_percent_quantile(probs: tuple, quality: int) -> None:
    assert _decide(setup=probs).setup_quality == quality


@pytest.mark.parametrize(
    ("probs", "state"),
    [((0.50, 0.25, 0.25), RiskState.DANGER), ((0.50, 0.30, 0.20), RiskState.CAUTION),
     ((0.55, 0.30, 0.15), RiskState.SAFE)],
)
def test_risk_state_most_severe_wins(probs: tuple, state: RiskState) -> None:
    risk = dict(zip((RiskState.SAFE, RiskState.CAUTION, RiskState.DANGER), probs))
    assert _decide(risk=risk).risk_state is state


def test_confidence_is_recomputed_from_mean_probs() -> None:
    d = _decide(direction=(0.70, 0.10, 0.20))
    assert d.confidence == pytest.approx((0.70 - 1 / 3) / (2 / 3))
