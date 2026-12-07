"""Expected calibration error (W5 digest, specs/10 T1)."""

from __future__ import annotations

import random

import pytest

from tests.conftest import impl


def test_ece_hand_worked() -> None:
    """2 bins: [.1,.3] mean .2 vs freq .5 → .3; [.7,.9] mean .8 vs freq 1 → .2; equal weights → .25."""
    b = impl("src.review.brier")
    assert b.ece([0.1, 0.3, 0.7, 0.9], [0, 1, 1, 1], n_bins=2) == pytest.approx(0.25)


def test_ece_perfect_and_empty() -> None:
    b = impl("src.review.brier")
    assert b.ece([0.0, 0.0, 1.0, 1.0], [0, 0, 1, 1]) == pytest.approx(0.0)
    with pytest.raises(ValueError):
        b.ece([], [])
    with pytest.raises(ValueError):
        b.ece([1.2], [1])                                   # same input checks as brier_score
    with pytest.raises(ValueError):
        b.ece([0.5], [1], n_bins=0)


def test_ece_matches_reliability_bins() -> None:
    b = impl("src.review.brier")
    rng = random.Random(11)
    p = [rng.random() for _ in range(500)]
    y = [int(rng.random() < q ** 1.3) for q in p]
    bins = b.reliability_bins(p, y, 10)
    want = sum(x.n / len(p) * abs(x.mean_p - x.freq) for x in bins if x.n)
    assert b.ece(p, y) == pytest.approx(want)
    assert 0.0 <= b.ece(p, y) <= 1.0
