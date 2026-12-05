"""Isotonic calibration fit (pool-adjacent-violators), pure Python. Produces the knots a CalibrationArtifact holds."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from src.risk.calibration import interpolate, shrink

__all__ = ["IsotonicMap", "fit_isotonic", "shrink"]


@dataclass(frozen=True)
class IsotonicMap:
    xs: tuple[float, ...]
    ys: tuple[float, ...]

    def __call__(self, x: float) -> float:
        return interpolate(x, list(self.xs), list(self.ys))


def fit_isotonic(x: Sequence[float], y: Sequence[int]) -> IsotonicMap:
    if len(x) != len(y) or not x:
        raise ValueError("x and y must be non-empty and aligned")
    groups: list[list[float]] = []                    # equal x first: [sum_y, weight, x]
    for xi, yi in sorted(zip(x, y)):
        if groups and groups[-1][2] == xi:
            groups[-1][0] += yi
            groups[-1][1] += 1
        else:
            groups.append([float(yi), 1.0, float(xi)])
    merged: list[list[float]] = []                    # PAV blocks: [sum_y, weight, sum_x]
    for sy, w, xv in groups:
        merged.append([sy, w, xv * w])
        while len(merged) > 1 and merged[-2][0] / merged[-2][1] > merged[-1][0] / merged[-1][1]:
            last = merged.pop()
            merged[-1] = [merged[-1][0] + last[0], merged[-1][1] + last[1], merged[-1][2] + last[2]]
    xs = tuple(round(m[2] / m[1], 6) for m in merged)
    ys = tuple(round(min(max(m[0] / m[1], 0.0), 1.0), 6) for m in merged)
    if len(xs) == 1:                                  # one distinct x (or all pooled): a constant map, as 2 knots
        xs, ys = xs * 2, ys * 2
    return IsotonicMap(xs, ys)
