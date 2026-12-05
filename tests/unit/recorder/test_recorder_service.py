"""RED: the 24/7 recorder survives disconnects, records gaps and reports health (02 L9, §5.3). Phase 4a task 1."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from specs.schemas import RawEvent, RecorderStatus
from tests.conftest import T0, impl


def ev(i: int) -> RawEvent:
    ts = T0 + timedelta(seconds=i)
    return RawEvent(source="hyperliquid", channel="trades", symbol="BTC", event_ts=ts,
                    recv_ts=ts + timedelta(milliseconds=20), seq=i, payload={"px": "100", "sz": "1"})


@dataclass
class FlakyFeed:
    """1st subscription: 2 events then ConnectionError. 2nd: 1 event, then sets stop."""

    stop: asyncio.Event
    subscriptions: int = 0

    async def stream(self):
        self.subscriptions += 1
        if self.subscriptions == 1:
            yield ev(0)
            yield ev(1)
            raise ConnectionError("ws closed")
        yield ev(5)
        self.stop.set()


@dataclass
class MemWriter:
    events: list[RawEvent] = field(default_factory=list)
    gaps: list[tuple[Any, ...]] = field(default_factory=list)

    def write(self, e: RawEvent) -> None:
        self.events.append(e)

    def write_gap(self, source: str, symbol: str, channel: str, start: datetime, end: datetime) -> None:
        self.gaps.append((source, symbol, channel, start, end))

    def close(self) -> None: ...


async def test_recorder_reconnects_and_records_a_gap(tmp_path: Path) -> None:
    svc_mod, status_mod, clock_mod = impl("src.recorder.service"), impl("src.recorder.status"), impl("src.common.clock")
    stop = asyncio.Event()
    clock = clock_mod.LiveClock()
    status = status_mod.StatusReporter(tmp_path / "status.json", clock)
    writer = MemWriter()
    feed = FlakyFeed(stop)
    svc = svc_mod.RecorderService(feed, writer, status, clock, backoff_s=(0.0,))
    await asyncio.wait_for(svc.run(stop), timeout=5)
    assert feed.subscriptions == 2
    assert [e.seq for e in writer.events] == [0, 1, 5]
    assert len(writer.gaps) == 1
    snap = status.snapshot()
    assert snap.events_total == 3 and snap.reconnects == 1


async def test_status_file_is_valid_recorder_status_json(tmp_path: Path) -> None:
    status_mod, clock_mod = impl("src.recorder.status"), impl("src.common.clock")
    path = tmp_path / "status.json"
    status = status_mod.StatusReporter(path, clock_mod.LiveClock(), every_s=0.01)
    status.on_event(ev(0))
    stop = asyncio.Event()
    task = asyncio.create_task(status.run(stop))
    await asyncio.sleep(0.1)
    stop.set()
    await asyncio.wait_for(task, timeout=2)
    parsed = RecorderStatus.model_validate_json(path.read_text(encoding="utf-8"))
    assert parsed.events_total == 1 and "BTC:trades" in parsed.last_event_ts
    assert not list(tmp_path.glob("*.tmp"))            # atomic replace leaves no temp file
    assert json.loads(path.read_text(encoding="utf-8"))["healthy"] in (True, False)
