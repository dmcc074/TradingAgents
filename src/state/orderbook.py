"""Order-book history with causal as-of lookups (02 §5.4)."""

from __future__ import annotations

import bisect
import statistics
from datetime import datetime, timedelta

from src.state.types import BookSnapshot


def obi(snap: BookSnapshot, levels: int) -> float:
    b = sum(lv.size for lv in snap.bids[:levels])
    a = sum(lv.size for lv in snap.asks[:levels])
    return 0.0 if b + a == 0 else (b - a) / (b + a)


def spread_bp(snap: BookSnapshot) -> float | None:
    mid = snap.mid
    if mid is None or mid <= 0:
        return None
    return (snap.asks[0].price - snap.bids[0].price) / mid * 1e4


def depth_notional(snap: BookSnapshot, levels: int = 5) -> float:
    return sum(lv.price * lv.size for lv in snap.bids[:levels]) + sum(lv.price * lv.size for lv in snap.asks[:levels])


class BookState:
    def __init__(self, retention: timedelta = timedelta(minutes=15)) -> None:
        self.retention = retention
        self._snaps: list[BookSnapshot] = []
        self._times: list[datetime] = []

    def apply(self, snap: BookSnapshot) -> None:
        if self._times and snap.event_ts < self._times[-1]:
            return  # out of order: ignored
        self._snaps.append(snap)
        self._times.append(snap.event_ts)
        cutoff = snap.event_ts - self.retention
        # keep one snapshot at or before the cutoff so as_of(cutoff) still resolves
        i = bisect.bisect_right(self._times, cutoff) - 1
        if i > 0:
            del self._snaps[:i]
            del self._times[:i]

    def latest(self) -> BookSnapshot | None:
        return self._snaps[-1] if self._snaps else None

    def as_of(self, ts: datetime) -> BookSnapshot | None:
        i = bisect.bisect_right(self._times, ts) - 1
        return self._snaps[i] if i >= 0 else None

    def _segments(self, start: datetime, end: datetime) -> list[tuple[BookSnapshot, float]]:
        """(snapshot, seconds in effect) covering [start, end]; empty if nothing was in effect."""
        first = self.as_of(start)
        i0 = bisect.bisect_right(self._times, start)
        i1 = bisect.bisect_right(self._times, end)
        chain = ([first] if first is not None else []) + self._snaps[i0:i1]
        if not chain:
            return []
        out: list[tuple[BookSnapshot, float]] = []
        for k, snap in enumerate(chain):
            seg_start = max(snap.event_ts, start)
            seg_end = chain[k + 1].event_ts if k + 1 < len(chain) else end
            out.append((snap, max((seg_end - seg_start).total_seconds(), 0.0)))
        return out

    def obi_time_weighted(self, levels: int, start: datetime, end: datetime) -> float | None:
        segs = self._segments(start, end)
        total = sum(w for _, w in segs)
        if not segs:
            return None
        if total <= 0:
            return obi(segs[-1][0], levels)
        return sum(obi(s, levels) * w for s, w in segs) / total

    def median_spread_bp(self, start: datetime, end: datetime) -> float | None:
        vals = [v for s, _ in self._segments(start, end) if (v := spread_bp(s)) is not None]
        return statistics.median(vals) if vals else None
