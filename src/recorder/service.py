"""24/7 market-data recorder (02 L9, §5.3). Never trades; reconnects forever; records gaps.

Dependency surface: stdlib + pydantic + src.common + src.marketdata (test-enforced).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Sequence

from src.common.clock import Clock
from src.marketdata.event_store import EventWriter
from src.marketdata.feed import MarketDataFeed
from src.recorder.status import StatusReporter

log = logging.getLogger("ta.recorder")


class RecorderService:
    def __init__(self, feed: MarketDataFeed, writer: EventWriter, status: StatusReporter, clock: Clock, *,
                 backoff_s: Sequence[float] = (1.0, 2.0, 5.0, 10.0, 30.0)) -> None:
        if not backoff_s:
            raise ValueError("backoff_s must not be empty")
        self.feed = feed
        self.writer = writer
        self.status = status
        self.clock = clock
        self.backoff_s = list(backoff_s)
        self._last_seen: dict[tuple[str, str, str], datetime] = {}
        self._pending_gaps: dict[tuple[str, str, str], datetime] = {}

    def _close_gap(self, key: tuple[str, str, str], end: datetime) -> None:
        start = self._pending_gaps.pop(key)
        self.writer.write_gap(key[0], key[1], key[2], start, end)
        self.status.on_gap()

    async def run(self, stop: asyncio.Event) -> None:
        attempt = 0
        try:
            while not stop.is_set():
                try:
                    async for ev in self.feed.stream():
                        key = (ev.source, ev.symbol, ev.channel)
                        if key in self._pending_gaps:
                            self._close_gap(key, ev.recv_ts)
                        self.writer.write(ev)
                        self.status.on_event(ev)
                        self._last_seen[key] = ev.recv_ts
                        attempt = 0
                        if stop.is_set():
                            break
                except (ConnectionError, OSError, TimeoutError) as exc:
                    log.warning("feed disconnected: %r", exc)
                if stop.is_set():
                    break
                # disconnected (error or stream end): open a gap for every key we were receiving
                self.status.on_reconnect("ws")
                for key, last in self._last_seen.items():
                    self._pending_gaps.setdefault(key, last)
                delay = self.backoff_s[min(attempt, len(self.backoff_s) - 1)]
                attempt += 1
                try:
                    await asyncio.wait_for(stop.wait(), timeout=delay)
                except TimeoutError:
                    pass
        finally:
            now = self.clock.now()
            for key in list(self._pending_gaps):
                self._close_gap(key, now)
