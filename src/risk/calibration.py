"""p_dir → calibrated win probability (spec 01 §2.4). Jev's confidence is dispersion, not a win rate.

Without an approved CalibrationArtifact there is no p_cal (cold start): paper may trade at a fixed tiny risk,
live refuses (gate G11 / live_guard).
"""

from __future__ import annotations

import bisect
from pathlib import Path

from specs.schemas import CalibrationArtifact, Regime


def shrink(p_hat: float, n: int, *, prior: float = 0.45, m: int = 50) -> float:
    """Bayesian shrinkage toward a conservative prior: (n·p̂ + m·prior)/(n + m)."""
    return (n * p_hat + m * prior) / (n + m) if n + m > 0 else prior


def interpolate(x: float, xs: list[float], ys: list[float]) -> float:
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    i = bisect.bisect_right(xs, x) - 1
    x0, x1, y0, y1 = xs[i], xs[i + 1], ys[i], ys[i + 1]
    return y0 if x1 == x0 else y0 + (y1 - y0) * (x - x0) / (x1 - x0)


class Calibrator:
    def __init__(self, artifact: CalibrationArtifact | None) -> None:
        self.artifact = artifact

    @classmethod
    def load(cls, path: Path | None) -> "Calibrator":
        if path is None or not Path(path).is_file():
            return cls(None)
        return cls(CalibrationArtifact.model_validate_json(Path(path).read_text(encoding="utf-8")))

    def assert_matches(self, model_id: str, question_set_version: str) -> None:
        """A promoted map must belong to the pinned model and question set (fail closed at startup)."""
        from src.common.errors import ConfigError

        a = self.artifact
        if a is None:
            return
        if a.model_id != model_id:
            raise ConfigError(f"calibration artifact is for model {a.model_id!r}, the pinned model is {model_id!r}"
                              " (dry-run or stale map promoted?)")
        if a.question_set_version != question_set_version:
            raise ConfigError(f"calibration artifact is for question set {a.question_set_version!r}, "
                              f"the runtime uses {question_set_version!r}")

    def is_ready(self, min_n: int) -> bool:
        return self.artifact is not None and self.artifact.n_total >= min_n

    def p_cal(self, p_dir: float, regime: Regime) -> float | None:
        a = self.artifact
        if a is None:
            return None
        if regime in a.by_regime and a.n_by_regime.get(regime, 0) > 0:
            xs, ys = a.by_regime[regime]
            n = a.n_by_regime[regime]
        else:
            xs, ys, n = a.x_knots, a.y_knots, a.n_total
        return shrink(interpolate(p_dir, list(xs), list(ys)), n, prior=a.prior_p, m=a.prior_m)
