"""Bracket outcome labelling (spec 01 §2.4). Offline only: the one module that reads bars AFTER a decision.

Callers must pass only bars that closed after the decision's as_of_ts. Same-bar stop and TP → LOSS.
R is the risk unit stop_frac + cost_frac, so a stop-out is exactly −1 R and a TP is b = (t − c)/(s + c).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Sequence

from specs.schemas import Direction
from src.state.types import Bar


@dataclass(frozen=True)
class BracketOutcome:
    label: int | None                                   # 1 win, 0 loss, None incomplete
    exit_reason: Literal["tp", "stop", "time", "incomplete"]
    exit_px: float | None
    r_multiple: float | None
    bars_used: int


def label_bracket(*, side: Direction, entry_px: float, stop_frac: float, tp_frac: float, horizon_bars: int,
                  future_bars: Sequence[Bar], cost_frac: float) -> BracketOutcome:
    if side is Direction.FLAT:
        raise ValueError("FLAT has no bracket outcome")
    if entry_px <= 0 or stop_frac <= 0 or tp_frac <= 0 or horizon_bars < 1:
        raise ValueError("invalid bracket")
    unit = stop_frac + cost_frac
    long = side is Direction.LONG
    stop_px = entry_px * (1 - stop_frac) if long else entry_px * (1 + stop_frac)
    tp_px = entry_px * (1 + tp_frac) if long else entry_px * (1 - tp_frac)
    window = list(future_bars[:horizon_bars])
    for i, bar in enumerate(window, start=1):
        hit_stop = bar.low <= stop_px if long else bar.high >= stop_px
        hit_tp = bar.high >= tp_px if long else bar.low <= tp_px
        if hit_stop:                                    # includes the same-bar case → conservative LOSS
            return BracketOutcome(0, "stop", stop_px, -1.0, i)
        if hit_tp:
            return BracketOutcome(1, "tp", tp_px, (tp_frac - cost_frac) / unit, i)
    if len(window) < horizon_bars:
        return BracketOutcome(None, "incomplete", None, None, len(window))
    last = window[-1].close
    ret = (last / entry_px - 1) if long else (1 - last / entry_px)
    net = ret - cost_frac
    return BracketOutcome(1 if net > 0 else 0, "time", last, net / unit, len(window))
