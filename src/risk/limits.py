"""Risk limits and the drawdown-tier → effective-limit mapping (L8)."""

from __future__ import annotations

import tomllib
from pathlib import Path

from pydantic import ValidationError

from specs.schemas import DrawdownTier, RiskLimits
from src.common.errors import ConfigError
from src.risk.kelly import EffectiveLimits


def load_risk_limits(path: Path) -> RiskLimits:
    if not Path(path).is_file():
        return RiskLimits()
    with Path(path).open("rb") as fh:
        data = tomllib.load(fh).get("risk", {})
    try:
        return RiskLimits(**data)
    except ValidationError as exc:
        raise ConfigError(f"invalid risk limits in {path}: {exc.errors()[0]['msg']}") from exc


def effective_limits(base: RiskLimits, tier: DrawdownTier) -> EffectiveLimits:
    if tier is DrawdownTier.NONE:
        return EffectiveLimits(base.kelly_multiplier, base.max_risk_per_trade, base.max_symbol_notional_frac,
                               base.max_gross_notional_frac, True)
    if tier is DrawdownTier.STEP_DOWN:
        f = base.step_down_cap_factor
        return EffectiveLimits(base.step_down_kelly_multiplier, base.max_risk_per_trade * f,
                               base.max_symbol_notional_frac * f, base.max_gross_notional_frac * f, True)
    # REDUCE_ONLY (10 %) and HALT (15 %): no new risk at all
    return EffectiveLimits(0.0, 0.0, 0.0, 0.0, False)
