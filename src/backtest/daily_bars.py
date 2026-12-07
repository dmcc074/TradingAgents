"""Daily aggregation of 5 m klines into UTC calendar-day bars, plus a cross-check against Binance's own 1d klines.

Implements specs/11_r1_architecture_plan.md §1 "Daily aggregation" (task T1):

- For each UTC date: open = the first available 5 m bar's open, close = the last available bar's close,
  high/low = max/min over the bars present, ``n_5m`` = bars present (288 when complete).
- A UTC day with no 5 m bars between the first and last present day raises ``DataIntegrityError``:
  a whole-day outage is reported, never invented.
- Days with ``n_5m < 288`` are kept; their open/close come from the nearest available bar.
- ``cross_check`` compares our daily close with the reference 1d close and reports the maximum and the 99th
  percentile of ``abs(ours / ref - 1)`` plus every day above ``flag_rel`` (0.10 %). It is reported, never used
  to patch data.

Pure numpy + stdlib; offline only.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta, timezone

import numpy as np

from src.common.errors import DataIntegrityError
from src.marketdata.binance_history import Kline

UTC = timezone.utc


@dataclass(frozen=True)
class DailyBar:
    day: date
    open: float
    high: float
    low: float
    close: float
    n_5m: int


@dataclass(frozen=True)
class CrossCheck:
    max_rel: float
    p99_rel: float
    flagged: tuple[tuple[date, float], ...]   # (day, rel) with rel > flag_rel, sorted by day
    n_compared: int
    missing_in_ref: int                       # our days with no reference bar (reference-only days are ignored)


def _utc_day(k: Kline) -> date:
    return k.open_ts.astimezone(UTC).date()


def aggregate_daily(klines: Sequence[Kline]) -> list[DailyBar]:
    """Aggregate strictly increasing 5 m klines into one ``DailyBar`` per UTC calendar day."""
    if not klines:
        raise DataIntegrityError("aggregate_daily: no klines")
    for prev, cur in zip(klines, klines[1:]):
        if cur.open_ts <= prev.open_ts:
            raise DataIntegrityError(
                f"aggregate_daily: open_ts not strictly increasing ({prev.open_ts} then {cur.open_ts})")

    out: list[DailyBar] = []
    day = _utc_day(klines[0])
    group: list[Kline] = []

    def flush() -> None:
        out.append(DailyBar(
            day=day, open=group[0].open, high=max(k.high for k in group), low=min(k.low for k in group),
            close=group[-1].close, n_5m=len(group)))

    for k in klines:
        d = _utc_day(k)
        if d != day:
            flush()
            if d != day + timedelta(days=1):
                raise DataIntegrityError(f"aggregate_daily: no 5 m bars for UTC day(s) {day + timedelta(days=1)}"
                                         f" .. {d - timedelta(days=1)}")
            day, group = d, []
        group.append(k)
    flush()
    return out


def cross_check(daily: Sequence[DailyBar], ref: Sequence[Kline], *, flag_rel: float = 0.0010) -> CrossCheck:
    """Compare daily closes with reference 1d kline closes (keyed by the reference bar's UTC open date)."""
    ref_close: dict[date, float] = {}
    for k in ref:
        d = _utc_day(k)
        if d in ref_close:
            raise DataIntegrityError(f"cross_check: duplicate reference day {d}")
        ref_close[d] = k.close

    days: list[date] = []
    rels: list[float] = []
    missing = 0
    for b in daily:
        rc = ref_close.get(b.day)
        if rc is None:
            missing += 1
            continue
        days.append(b.day)
        rels.append(abs(b.close / rc - 1.0))

    if not rels:
        raise DataIntegrityError("cross_check: no overlapping days between daily bars and the reference")
    arr = np.asarray(rels, dtype=float)
    flagged = tuple(sorted((d, r) for d, r in zip(days, rels) if r > flag_rel))
    return CrossCheck(max_rel=float(arr.max()), p99_rel=float(np.quantile(arr, 0.99)), flagged=flagged,
                      n_compared=len(rels), missing_in_ref=missing)
