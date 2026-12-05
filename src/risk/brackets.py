"""The ONLY source of stop-loss / take-profit prices (L7). The model never supplies prices."""

from __future__ import annotations

import math
from dataclasses import dataclass

from specs.schemas import Direction, StrategyConfig


@dataclass(frozen=True)
class Bracket:
    side: Direction
    entry_px: float
    stop_frac: float
    tp_frac: float
    stop_px: float
    tp_px: float


def compute_bracket(side: Direction, entry_px: float, atr_bp: float, cfg: StrategyConfig) -> Bracket:
    if side is Direction.FLAT:
        raise ValueError("FLAT has no bracket")
    if not (math.isfinite(entry_px) and entry_px > 0 and math.isfinite(atr_bp) and atr_bp >= 0):
        raise ValueError("entry_px must be > 0 and atr_bp ≥ 0, both finite")
    stop_bp = min(max(cfg.stop_atr_mult * atr_bp, cfg.stop_min_bp), cfg.stop_max_bp)
    stop_frac = stop_bp / 1e4
    tp_frac = cfg.tp_stop_ratio * stop_frac
    if side is Direction.LONG:
        stop_px, tp_px = entry_px * (1 - stop_frac), entry_px * (1 + tp_frac)
    else:
        stop_px, tp_px = entry_px * (1 + stop_frac), entry_px * (1 - tp_frac)
    return Bracket(side, entry_px, stop_frac, tp_frac, stop_px, tp_px)
