"""W0 cost-feasible trade structure grid (specs/05_w0_structure_grid.md). OFFLINE ONLY: never imported by the trader.

For signal-free entries it measures, per bracket shape and cost case, the win rate, the net payoff and therefore the
win-rate LIFT a signal would need. ``label_bracket`` (src/backtest/bracket_labeler.py) is the reference; the numpy
path here is a speed path proven equal to it by tests/unit/backtest/test_structure_passage.py.

Timing: decision at the close of bar T; entry at the OPEN of bar T+1 (index ``e``); barriers scanned over bars
e .. e+h-1. Same-bar stop and TP → stop (the reference's conservative rule).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np

from specs.schemas import CostScenario
from src.state.types import Bar

REASONS = ("tp", "stop", "time", "incomplete")
TP, STOP, TIME, INCOMPLETE = 0, 1, 2, 3
_NO_HIT = np.iinfo(np.int64).max


# ----------------------------------------------------------------------------- costs (from config only)
@dataclass(frozen=True)
class CostCase:
    """Per-leg cost in bp (fee + slippage). Every number comes from a CostScenario; none are written here."""

    name: str
    entry_bp: float
    tp_exit_bp: float
    stop_exit_bp: float
    time_exit_bp: float
    sensitivity: bool = False       # not representable in CostScenario (exit_liquidity is locked to taker)
    reference_only: bool = False    # not an executable venue for the operator (L1: UK spot, long/flat)

    def exit_bp(self, reason: int) -> float:
        return {TP: self.tp_exit_bp, STOP: self.stop_exit_bp, TIME: self.time_exit_bp}[reason]


def _leg(p: CostScenario, liquidity: str) -> float:
    return (p.maker_bp if liquidity == "maker" else p.taker_bp) + p.slippage_bp


def cost_cases(profiles: Mapping[str, CostScenario]) -> list[CostCase]:
    out: list[CostCase] = []
    for name in sorted(profiles):
        p = profiles[name]
        entry, exit_ = _leg(p, p.entry_liquidity), _leg(p, p.exit_liquidity)
        ref = p.venue_kind == "perp"
        out.append(CostCase(name, entry, exit_, exit_, exit_, reference_only=ref))
        if name == "uk_spot_limit":
            # SENSITIVITY: a resting TP limit fills as maker in reality; stop and time exits stay taker.
            out.append(CostCase(f"{name}+maker_tp", entry, _leg(p, "maker"), exit_, exit_, sensitivity=True))
    return out


# ----------------------------------------------------------------------------- vectorised first passage
@dataclass
class BarArrays:
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray            # noqa: E741  (OHLC naming)
    c: np.ndarray
    open_s: np.ndarray       # open time, epoch seconds (int64)
    interval_s: int

    @classmethod
    def from_bars(cls, bars: Sequence[Bar]) -> "BarArrays":
        if not bars:
            raise ValueError("no bars")
        iv = bars[0].interval_s
        return cls(np.array([b.open for b in bars], dtype=np.float64),
                   np.array([b.high for b in bars], dtype=np.float64),
                   np.array([b.low for b in bars], dtype=np.float64),
                   np.array([b.close for b in bars], dtype=np.float64),
                   np.array([int(b.open_ts.timestamp()) for b in bars], dtype=np.int64), iv)

    @property
    def n(self) -> int:
        return int(self.o.shape[0])


@dataclass(frozen=True)
class Hits:
    stop_k: np.ndarray       # 0-based offset of the first stop-touching bar from the entry bar, or _NO_HIT
    tp_k: np.ndarray
    long: bool
    stop_frac: float
    tp_frac: float


def entry_prices(arr: BarArrays, entries: np.ndarray) -> np.ndarray:
    return arr.o[entries]


def first_hits(arr: BarArrays, entries: np.ndarray, *, long: bool, stop_frac: float, tp_frac: float,
               max_h: int) -> Hits:
    """First bar (offset k ≥ 0 from the entry bar) touching each barrier within max_h bars, clipped to the data."""
    entries = np.asarray(entries, dtype=np.int64)
    px = arr.o[entries]
    # Same float formulas as label_bracket, so exact touches agree bit for bit.
    stop_px = px * (1 - stop_frac) if long else px * (1 + stop_frac)
    tp_px = px * (1 + tp_frac) if long else px * (1 - tp_frac)
    stop_k = np.full(entries.shape, _NO_HIT, dtype=np.int64)
    tp_k = np.full(entries.shape, _NO_HIT, dtype=np.int64)
    for k in range(max_h):
        idx = entries + k
        live = idx < arr.n
        if not live.any():
            break
        j = np.where(live, idx, 0)
        if long:
            s_hit, t_hit = arr.l[j] <= stop_px, arr.h[j] >= tp_px
        else:
            s_hit, t_hit = arr.h[j] >= stop_px, arr.l[j] <= tp_px
        s_new = live & s_hit & (stop_k == _NO_HIT)
        t_new = live & t_hit & (tp_k == _NO_HIT)
        stop_k[s_new] = k
        tp_k[t_new] = k
    return Hits(stop_k, tp_k, long, stop_frac, tp_frac)


def classify(arr: BarArrays, entries: np.ndarray, hits: Hits, horizon: int
             ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(reason code, exit price, bars used) per entry for one horizon; mirrors label_bracket exactly."""
    entries = np.asarray(entries, dtype=np.int64)
    avail = np.minimum(horizon, arr.n - entries)           # bars actually present in the window
    first = np.minimum(hits.stop_k, hits.tp_k)
    hit = first < avail
    is_stop = hit & (hits.stop_k == first)                 # same bar → stop
    is_tp = hit & ~is_stop
    full = avail >= horizon
    is_time = ~hit & full
    reason = np.full(entries.shape, INCOMPLETE, dtype=np.int8)
    reason[is_tp], reason[is_stop], reason[is_time] = TP, STOP, TIME
    px = arr.o[entries]
    stop_px = px * (1 - hits.stop_frac) if hits.long else px * (1 + hits.stop_frac)
    tp_px = px * (1 + hits.tp_frac) if hits.long else px * (1 - hits.tp_frac)
    exit_px = np.full(entries.shape, np.nan)
    exit_px[is_stop], exit_px[is_tp] = stop_px[is_stop], tp_px[is_tp]
    last = np.clip(entries + horizon - 1, 0, arr.n - 1)
    exit_px[is_time] = arr.c[last[is_time]]
    used = np.where(hit, first + 1, avail).astype(np.int64)
    return reason, exit_px, used


def valid_entries(arr: BarArrays, entries: np.ndarray, *, horizon: int) -> np.ndarray:
    """True iff entry e has a decision bar e-1 and bars e-1 .. e+horizon-1 are present and contiguous."""
    entries = np.asarray(entries, dtype=np.int64)
    step = np.diff(arr.open_s) != arr.interval_s          # gap[j-1] → bar j does not follow bar j-1
    gap_at = np.concatenate([[0], step.astype(np.int64)])
    csum = np.concatenate([[0], np.cumsum(gap_at)])        # csum[i] = gaps at bars < i
    end = entries + horizon                                # exclusive
    fits = (entries >= 1) & (end <= arr.n)
    endc = np.clip(end, 0, arr.n)
    startc = np.clip(entries, 0, arr.n)
    no_gap = (csum[endc] - csum[startc]) == 0              # no gap at bars e .. e+h-1 (gap at e ⇒ e-1→e jump)
    return fits & no_gap
