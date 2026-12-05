"""Bars built from trades (02 ADR-0006).

- Half-open intervals [open, close): a trade exactly at ``close`` belongs to the next bar.
- A bar closes when a later-interval trade arrives, or when the clock passes ``close + grace``.
- Late trades (event_ts before an already-closed boundary) are counted and never applied.
- Intervals without trades produce no bar.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable

from src.state.types import Bar, Trade

UTC = timezone.utc
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class _Open:
    __slots__ = ("open_ts", "close_ts", "o", "h", "l", "c", "vol", "buy", "n", "big", "last_ev", "last_rv")

    def __init__(self, open_ts: datetime, close_ts: datetime, t: Trade) -> None:
        self.open_ts, self.close_ts = open_ts, close_ts
        self.o = self.h = self.l = self.c = t.price
        self.vol = self.buy = 0.0
        self.n = self.big = 0
        self.last_ev, self.last_rv = t.event_ts, t.recv_ts


class BarBuilder:
    def __init__(self, symbol: str, interval_s: int, *, close_grace_s: float = 2.0,
                 big_print_size: Callable[[], float | None] | None = None) -> None:
        self.symbol = symbol
        self.interval_s = interval_s
        self.grace = timedelta(seconds=close_grace_s)
        self._big = big_print_size
        self._big_threshold: float | None = big_print_size() if big_print_size else None
        self._cur: _Open | None = None
        self._closed_until: datetime | None = None
        self._late = 0

    @property
    def late_trades(self) -> int:
        return self._late

    def _bucket(self, ts: datetime) -> datetime:
        secs = int((ts - _EPOCH).total_seconds() // self.interval_s) * self.interval_s
        return _EPOCH + timedelta(seconds=secs)

    def _close(self) -> Bar:
        b = self._cur
        assert b is not None
        bar = Bar(symbol=self.symbol, interval_s=self.interval_s, open_ts=b.open_ts, close_ts=b.close_ts,
                  open=b.o, high=b.h, low=b.l, close=b.c, volume=b.vol, taker_buy_volume=b.buy, trade_count=b.n,
                  big_prints=b.big, last_event_ts=b.last_ev, last_recv_ts=b.last_rv)
        self._closed_until = b.close_ts
        self._cur = None
        if self._big:
            self._big_threshold = self._big()      # threshold for the next bar uses only past trades
        return bar

    def _apply(self, t: Trade) -> None:
        b = self._cur
        assert b is not None
        b.h = max(b.h, t.price)
        b.l = min(b.l, t.price)
        b.c = t.price
        b.vol += t.size
        if t.side == "buy":
            b.buy += t.size
        b.n += 1
        if self._big_threshold is not None and t.size > self._big_threshold:
            b.big += 1
        b.last_ev, b.last_rv = t.event_ts, t.recv_ts

    def on_trade(self, trade: Trade) -> list[Bar]:
        start = self._bucket(trade.event_ts)
        if self._closed_until is not None and trade.event_ts < self._closed_until:
            self._late += 1
            return []
        closed: list[Bar] = []
        if self._cur is not None:
            if start < self._cur.open_ts:
                self._late += 1
                return []
            if start > self._cur.open_ts:
                closed.append(self._close())
        if self._cur is None:
            self._cur = _Open(start, start + timedelta(seconds=self.interval_s), trade)
        self._apply(trade)
        return closed

    def on_clock(self, now: datetime) -> list[Bar]:
        if self._cur is not None and now >= self._cur.close_ts + self.grace:
            return [self._close()]
        return []
