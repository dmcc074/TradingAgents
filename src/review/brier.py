"""Brier score and reliability (calibration) diagnostics. Pure Python."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Sequence


def _check(p: Sequence[float], y: Sequence[int]) -> None:
    if len(p) != len(y):
        raise ValueError("p and y must have the same length")
    for v in p:
        if not (isinstance(v, (int, float)) and math.isfinite(v) and 0.0 <= v <= 1.0):
            raise ValueError(f"probability out of range: {v!r}")
    for v in y:
        if v not in (0, 1):
            raise ValueError(f"label must be 0 or 1: {v!r}")


def brier_score(p: Sequence[float], y: Sequence[int]) -> float:
    _check(p, y)
    if not p:
        raise ValueError("empty input")
    return sum((pi - yi) ** 2 for pi, yi in zip(p, y)) / len(p)


def brier_by(p: Sequence[float], y: Sequence[int], groups: Sequence[str]) -> dict[str, float]:
    _check(p, y)
    if len(groups) != len(p):
        raise ValueError("groups must align with p")
    acc: dict[str, list[tuple[float, int]]] = defaultdict(list)
    for pi, yi, g in zip(p, y, groups):
        acc[g].append((pi, yi))
    return {g: brier_score([a for a, _ in v], [b for _, b in v]) for g, v in acc.items()}


@dataclass(frozen=True)
class ReliabilityBin:
    lo: float
    hi: float
    n: int
    mean_p: float | None
    freq: float | None


def reliability_bins(p: Sequence[float], y: Sequence[int], n_bins: int = 10) -> list[ReliabilityBin]:
    _check(p, y)
    if n_bins < 1:
        raise ValueError("n_bins must be ≥ 1")
    buckets: list[list[tuple[float, int]]] = [[] for _ in range(n_bins)]
    for pi, yi in zip(p, y):
        buckets[min(int(pi * n_bins), n_bins - 1)].append((pi, yi))
    out = []
    for i, b in enumerate(buckets):
        out.append(ReliabilityBin(i / n_bins, (i + 1) / n_bins, len(b),
                                  sum(x for x, _ in b) / len(b) if b else None,
                                  sum(v for _, v in b) / len(b) if b else None))
    return out


def ece(p: Sequence[float], y: Sequence[int], n_bins: int = 10) -> float:
    """Expected calibration error: Σ_b (n_b / N) · |mean_p_b − freq_b| over equal-width probability bins."""
    _check(p, y)
    if not p:
        raise ValueError("empty input")
    return sum(b.n / len(p) * abs(b.mean_p - b.freq)            # type: ignore[operator]
               for b in reliability_bins(p, y, n_bins) if b.n)
