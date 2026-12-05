"""Fractional-Kelly sizing from a calibrated win probability (spec 01 §2.4, L8). Pure functions."""

from __future__ import annotations

import math
from dataclasses import dataclass

from specs.schemas import ReasonCode


def payoff_ratio(stop_frac: float, tp_frac: float, cost_frac: float) -> float:
    """Net win/loss ratio b = (t − c)/(s + c)."""
    if stop_frac <= 0 or tp_frac <= 0 or cost_frac < 0:
        raise ValueError("stop/tp must be > 0 and costs ≥ 0")
    return (tp_frac - cost_frac) / (stop_frac + cost_frac)


def breakeven_p(b: float) -> float:
    return 1.0 / (1.0 + b) if b > 0 else 1.0


def kelly_fraction(p: float, b: float) -> float:
    return p - (1.0 - p) / b if b > 0 else -1.0


@dataclass(frozen=True)
class EffectiveLimits:
    kelly_multiplier: float
    max_risk_per_trade: float
    max_symbol_notional_frac: float
    max_gross_notional_frac: float
    entries_allowed: bool


@dataclass(frozen=True)
class SizingResult:
    risk_frac: float
    notional: float
    qty: float
    reject: ReasonCode | None     # G11_NO_EDGE | G11_NOT_CALIBRATED | G12_SIZE_BELOW_MIN


def _reject(code: ReasonCode) -> SizingResult:
    return SizingResult(0.0, 0.0, 0.0, code)


def size_position(*, p_cal: float | None, b: float, stop_frac: float, cost_frac: float, equity: float,
                  price: float, lot_size: float, min_notional: float, gross_used: float, eff: EffectiveLimits,
                  edge_buffer: float, cold_start_paper_risk: float | None) -> SizingResult:
    if equity <= 0 or price <= 0 or lot_size <= 0:
        return _reject(ReasonCode.G12_SIZE_BELOW_MIN)
    if p_cal is None:
        if cold_start_paper_risk is None:
            return _reject(ReasonCode.G11_NOT_CALIBRATED)
        # Without p_cal the only checkable edge is the payoff itself: a take-profit that does not cover the round
        # trip (b ≤ 0) loses even when it is hit. Calibration data does not need these trades (shadow labels).
        if b <= 0:
            return _reject(ReasonCode.G11_NO_EDGE)
        target = min(cold_start_paper_risk, eff.max_risk_per_trade)
    else:
        k = kelly_fraction(p_cal, b)
        if b <= 0 or p_cal < breakeven_p(b) + edge_buffer or k <= 0:
            return _reject(ReasonCode.G11_NO_EDGE)
        target = min(eff.kelly_multiplier * k, eff.max_risk_per_trade)
    loss_frac = stop_frac + cost_frac
    notional = target * equity / loss_frac
    capped = min(notional, eff.max_symbol_notional_frac * equity,
                 eff.max_gross_notional_frac * equity - gross_used)
    risk_frac = target if capped >= notional else max(capped, 0.0) * loss_frac / equity
    qty = math.floor(max(capped, 0.0) / price / lot_size + 1e-9) * lot_size
    qty = round(qty, 12)
    final_notional = qty * price
    if qty <= 0 or final_notional < min_notional:
        return _reject(ReasonCode.G12_SIZE_BELOW_MIN)
    return SizingResult(risk_frac=risk_frac, notional=final_notional, qty=qty, reject=None)
