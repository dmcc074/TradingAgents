"""Phase 5 brief item 5: overfitting in the overnight review loop.

On the Gate 5 build the nightly loop (a) proposed the LOWEST confidence gate whose in-sample mean R was > 0 — selection
on noise over an 8-value grid, no significance bar, no out-of-sample check, and it could LOOSEN the gate; and (b) marked
a calibration map "eligible for promotion" on raw count alone, although labels overlap (a decision every 5 min, a 1 h
bracket horizon) and the only improvement it measured was in-sample.
"""

from __future__ import annotations

import random
from datetime import timedelta

from specs.schemas import RiskLimits
from tests.conftest import T0, impl


def _o(i: int, *, step_min: int = 60, conf: float = 0.81, win: bool, p: float = 0.7, symbol: str = "BTC"):
    n = impl("src.review.nightly_postmortem")
    ts = (T0 - timedelta(days=60) + timedelta(minutes=step_min * i)).isoformat()
    return n.Outcome(decision_id=f"d{symbol}{i}", as_of_ts=ts, p_dir=p, regime="trending", label=int(win),
                     r_multiple=1.6 if win else -1.0, origin="shadow:jev", confidence=conf, symbol=symbol)


def _edge(n: int, start: int = 0, win_rate: float = 0.6, seed: int = 1):
    rng = random.Random(seed)
    return [_o(start + i, win=rng.random() < win_rate) for i in range(n)]


# ----------------------------------------------------------------------------- independence
def test_overlapping_labels_are_thinned_to_one_per_horizon_per_symbol() -> None:
    n = impl("src.review.nightly_postmortem")
    five_min = [_o(i, step_min=5, win=True) for i in range(120)] + [_o(i, step_min=5, win=True, symbol="ETH")
                                                                   for i in range(120)]
    kept = n.independent(five_min)
    assert len(kept) == 20                                           # 10 h per symbol at a 1 h horizon


# ----------------------------------------------------------------------------- threshold proposal
def test_in_sample_edge_that_fails_out_of_sample_does_not_move_the_gate() -> None:
    n = impl("src.review.nightly_postmortem")
    data = _edge(100) + [_o(100 + i, win=False) for i in range(43)]   # edge early, pure losses in the holdout
    prop = n._threshold_proposal(data, RiskLimits(confidence_gate=0.86))
    assert prop["proposed"]["confidence_gate"] == 0.86 and prop["changes"] == {}
    assert "holdout" in prop["reason"]


def test_a_confirmed_edge_may_be_proposed() -> None:
    n = impl("src.review.nightly_postmortem")
    prop = n._threshold_proposal(_edge(200, seed=3), RiskLimits(confidence_gate=0.86))
    assert prop["proposed"]["confidence_gate"] == 0.80
    assert prop["evidence"][0]["train"]["lcb_r"] > 0 and prop["evidence"][0]["holdout"]["mean_r"] > 0


def test_noise_never_moves_the_gate() -> None:
    n = impl("src.review.nightly_postmortem")
    moved = 0
    for seed in range(20):
        data = _edge(150, win_rate=1 / 2.6, seed=seed)                # 1.6·p − (1 − p) = 0 → zero edge
        moved += n._threshold_proposal(data, RiskLimits(confidence_gate=0.86))["changes"] != {}
    assert moved <= 1                                                # ≤ 5 % false proposals on pure noise


# ----------------------------------------------------------------------------- calibration promotion
def _overconfident(count: int, step_min: int, seed: int = 0):
    n = impl("src.review.nightly_postmortem")
    rng = random.Random(seed)
    out = []
    for i in range(count):
        p = round(rng.uniform(0.5, 0.95), 2)
        win = rng.random() < p - 0.1
        out.append(n.Outcome(decision_id=f"c{i}", as_of_ts=(T0 - timedelta(days=60) +
                                                             timedelta(minutes=step_min * i)).isoformat(),
                             p_dir=p, regime="trending", label=int(win), r_multiple=1.6 if win else -1.0,
                             origin="shadow:jev", confidence=0.85, symbol="BTC"))
    return out


def test_calibration_needs_independent_samples_not_raw_count() -> None:
    n = impl("src.review.nightly_postmortem")
    data = _overconfident(400, step_min=5)                             # 400 rows, ~34 independent
    _, meta = n._calibration(data, "jev-1.14.0", T0 - timedelta(days=30), T0, T0, RiskLimits())
    assert meta["n_total"] == 400 and meta["n_independent"] < 300 and meta["eligible_for_promotion"] is False


def test_calibration_eligibility_is_judged_out_of_sample() -> None:
    n = impl("src.review.nightly_postmortem")
    data = _overconfident(1000, step_min=60)
    _, meta = n._calibration(data, "jev-1.14.0", T0 - timedelta(days=60), T0, T0, RiskLimits())
    assert meta["n_independent"] >= 300
    assert meta["brier_calibrated_holdout"] < meta["brier_raw_holdout"]
    assert meta["eligible_for_promotion"] is True
