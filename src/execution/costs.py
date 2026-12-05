"""Cost model (L2, ADR-0007). Fees come from config/cost_profiles.toml, sourced and dated; never invented."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from specs.schemas import CostScenario, Direction
from src.common.errors import ConfigError

EIGHT_HOURS_S = 8 * 3600


class CostModel:
    def __init__(self, profile: CostScenario) -> None:
        self.profile = profile

    def fee_bp(self, liquidity: Literal["maker", "taker"]) -> float:
        return self.profile.maker_bp if liquidity == "maker" else self.profile.taker_bp

    def fee(self, notional: float, liquidity: Literal["maker", "taker"]) -> float:
        if notional < 0:
            raise ValueError("notional must be ≥ 0")
        return abs(notional) * self.fee_bp(liquidity) / 1e4

    @property
    def slippage_frac(self) -> float:
        return self.profile.slippage_bp / 1e4

    @property
    def exit_cost_frac(self) -> float:
        """Exit fee + slippage as a fraction of notional: what closing a position now would cost."""
        return (self.fee_bp(self.profile.exit_liquidity) + self.profile.slippage_bp) / 1e4

    def round_trip_cost_frac(self, *, funding_8h_bp: float, horizon_s: int, side: Direction | None = None) -> float:
        """Entry fee (per profile) + taker exit + 2× slippage + funding over the horizon (perps, cost side only).

        Longs pay positive funding, shorts pay negative funding; with the side unknown, |funding| (conservative).
        """
        p = self.profile
        bp = self.fee_bp(p.entry_liquidity) + self.fee_bp(p.exit_liquidity) + 2 * p.slippage_bp
        if p.venue_kind == "perp":
            if side is Direction.LONG:
                paid = max(funding_8h_bp, 0.0)
            elif side is Direction.SHORT:
                paid = max(-funding_8h_bp, 0.0)
            else:
                paid = abs(funding_8h_bp)
            bp += paid * horizon_s / EIGHT_HOURS_S
        return bp / 1e4


def load_cost_profiles(path: Path) -> dict[str, CostScenario]:
    if not Path(path).is_file():
        raise ConfigError(f"cost profile file missing: {path}")
    with Path(path).open("rb") as fh:
        data = tomllib.load(fh)
    out: dict[str, CostScenario] = {}
    for name, body in data.get("profile", {}).items():
        try:
            out[name] = CostScenario(name=name, **body)
        except ValidationError as exc:
            raise ConfigError(f"invalid cost profile {name!r}: {exc.errors()[0]['msg']}") from exc
    if not out:
        raise ConfigError(f"no [profile.*] tables in {path}")
    return out
