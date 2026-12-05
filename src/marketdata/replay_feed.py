"""Replay feed (02 §5.2): recorded events in receive-time order, driving a ReplayClock."""

from __future__ import annotations

from pathlib import Path
from typing import AsyncIterator, Sequence

from specs.schemas import RawEvent
from src.common.clock import ReplayClock
from src.marketdata.event_store import read_events


class ReplayFeed:
    def __init__(self, files: Sequence[Path], clock: ReplayClock) -> None:
        self.files = list(files)
        self.clock = clock

    async def stream(self) -> AsyncIterator[RawEvent]:
        events = list(read_events(self.files))
        # stable: recv_ts, then source sequence, then file order
        events.sort(key=lambda e: (e.recv_ts, e.seq))
        for ev in events:
            if ev.recv_ts > self.clock.now():
                self.clock.advance_to(ev.recv_ts)
            yield ev
