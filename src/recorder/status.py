"""Recorder health heartbeat: atomic status.json (02 §5.3)."""

from __future__ import annotations

import asyncio
import os
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from specs.schemas import RawEvent, RecorderStatus
from src.common.clock import Clock

MIN_FREE_GB = 2.0
STALE_AFTER = timedelta(seconds=60)


class StatusReporter:
    def __init__(self, path: Path, clock: Clock, every_s: float = 30.0) -> None:
        self.path = Path(path)
        self.clock = clock
        self.every_s = every_s
        self._started = clock.now()
        self._last: dict[str, datetime] = {}
        self._last_recv: datetime | None = None
        self._events = 0
        self._reconnects = 0
        self._gaps = 0

    def on_event(self, ev: RawEvent) -> None:
        self._events += 1
        self._last[f"{ev.symbol}:{ev.channel}"] = ev.event_ts
        self._last_recv = ev.recv_ts

    def on_reconnect(self, channel: str) -> None:
        self._reconnects += 1

    def on_gap(self) -> None:
        self._gaps += 1

    def _disk_free_gb(self) -> float:
        target = self.path.parent if self.path.parent.exists() else Path.cwd()
        return shutil.disk_usage(target).free / 1e9

    def snapshot(self) -> RecorderStatus:
        now = self.clock.now()
        free = self._disk_free_gb()
        fresh = self._last_recv is not None and now - self._last_recv <= STALE_AFTER
        return RecorderStatus(ts=now, started_ts=self._started, last_event_ts=dict(self._last),
                              events_total=self._events, reconnects=self._reconnects, gaps=self._gaps,
                              disk_free_gb=round(free, 3), healthy=bool(fresh and free >= MIN_FREE_GB))

    def write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(self.snapshot().model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            self.write()
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.every_s)
            except TimeoutError:
                pass
        self.write()
