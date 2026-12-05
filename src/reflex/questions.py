"""Frozen, versioned Jev question set (spec 01 §3). Changing ANY text requires a new QUESTION_SET_VERSION,
because cached responses and calibration are keyed by it."""

from __future__ import annotations

from typing import Final

from specs.schemas import QUESTION_SET_VERSION as _QSV

QUESTION_SET_VERSION: Final = _QSV        # "qset/1"

_CONTEXT = ("The state is a numeric snapshot of one crypto market at a 5-minute bar close: returns and distances "
            "in basis points (px), realised volatility (vol), order-book and trade flow (flow), perpetual-futures "
            "context (deriv) and the system's own position (pos).")

REGIME_OPTIONS: Final = {
    "trending": "price is moving persistently in one direction with orderly volatility",
    "mean_reverting": "price is oscillating around a level; moves tend to retrace",
    "high_vol": "volatility is elevated but the market is functioning normally",
    "crisis": "disorderly market: crash or squeeze dynamics, liquidity vacuum, extreme flow",
}
DIRECTION_OPTIONS: Final = {
    "long": "expected upside over the next 1 hour clearly exceeds downside",
    "short": "expected downside over the next 1 hour clearly exceeds upside",
    "flat": "no clear edge over the next 1 hour; stay out",
}
SETUP_LEVELS: Final = (
    "none: no tradeable setup",
    "weak: a setup exists but evidence is thin or conflicting",
    "valid: a clear setup with supporting flow and volatility context",
    "strong: an unusually clean setup with multiple confirming signals",
)
RISK_OPTIONS: Final = {
    "safe": "conditions are normal for taking a small position",
    "caution": "conditions are unusual; risk of adverse moves is elevated",
    "danger": "conditions are hazardous; no new risk should be taken",
}


def build_questions() -> dict:
    from typesafe_sdk import Choice, Noul, Score

    return {
        "regime": Choice(instructions=f"{_CONTEXT} Classify the current market regime.", criteria=dict(REGIME_OPTIONS)),
        "direction": Choice(instructions=f"{_CONTEXT} Best position for the next 1 hour given the snapshot.",
                            criteria=dict(DIRECTION_OPTIONS)),
        "toxic_flow": Noul(instructions=f"{_CONTEXT} Is the current order flow toxic, i.e. adversely informed, "
                                        "so that a new position would likely be picked off?"),
        "setup_quality": Score(instructions=f"{_CONTEXT} Rate the quality of any trading setup present.",
                               criteria=list(SETUP_LEVELS)),
        "risk_state": Choice(instructions=f"{_CONTEXT} Assess the current risk environment for opening a position.",
                             criteria=dict(RISK_OPTIONS)),
    }
