"""Edge evaluation across arms × cost profiles (spec 01 §8, Gate 4a). Bootstrap CI of mean R per trade.

Needs RECORDED market data (≥ the spec 01 §8 sample sizes) before it means anything; synthetic fixtures only
exercise the code path.
"""

from __future__ import annotations

import random
import statistics
from dataclasses import dataclass
from typing import TYPE_CHECKING, Mapping, Sequence

if TYPE_CHECKING:
    from src.backtest.replay import ReplayResult


@dataclass(frozen=True)
class ArmStats:
    key: str
    n_trades: int
    mean_pnl: float | None
    ci95: tuple[float, float] | None
    final_equity: float


@dataclass(frozen=True)
class EdgeReport:
    arms: tuple[ArmStats, ...]


def bootstrap_mean_ci(values: Sequence[float], *, n_boot: int = 2000, seed: int = 0,
                      alpha: float = 0.05) -> tuple[float, float]:
    if not values:
        raise ValueError("no values")
    rng = random.Random(seed)
    n = len(values)
    means = sorted(statistics.fmean(rng.choices(values, k=n)) for _ in range(n_boot))
    lo = means[int(alpha / 2 * n_boot)]
    hi = means[min(n_boot - 1, int((1 - alpha / 2) * n_boot))]
    return lo, hi


def evaluate_arms(results: Mapping[str, "ReplayResult"], *, n_boot: int = 2000, seed: int = 0) -> EdgeReport:
    """``results`` keys are "<arm>/<profile>" (e.g. "jev/uk_spot_market")."""
    out = []
    for key in sorted(results):
        r = results[key]
        pnl = [t.pnl for t in r.trades if t.pnl is not None]
        out.append(ArmStats(key=key, n_trades=len(pnl), mean_pnl=statistics.fmean(pnl) if pnl else None,
                            ci95=bootstrap_mean_ci(pnl, n_boot=n_boot, seed=seed) if len(pnl) >= 2 else None,
                            final_equity=r.final_equity))
    return EdgeReport(arms=tuple(out))
