"""RED: recorder event store — hourly files, gap markers, integrity, replay ordering (02 ADR-0005, §5.2)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from specs.schemas import RawEvent
from tests.conftest import T0, impl


def ev(offset_s: float, channel: str = "trades", recv_lag_ms: int = 50) -> RawEvent:
    ts = T0 + timedelta(seconds=offset_s)
    return RawEvent(source="hyperliquid", symbol="BTC", channel=channel, event_ts=ts, seq=int(offset_s * 1000),
                    recv_ts=ts + timedelta(milliseconds=recv_lag_ms), payload={"px": "100.0", "sz": "0.1"})


def _writer(tmp_path: Path):
    return impl("src.marketdata.event_store").EventWriter(tmp_path, impl("src.common.clock").ReplayClock(T0))


def test_round_trip_preserves_events(tmp_path: Path) -> None:
    es = impl("src.marketdata.event_store")
    w = _writer(tmp_path)
    events = [ev(i) for i in range(10)]
    for e in events:
        w.write(e)
    w.close()
    assert list(es.read_events(sorted(tmp_path.rglob("*.jsonl*")))) == events


def test_rotates_hourly_with_sha256_sidecar(tmp_path: Path) -> None:
    w = _writer(tmp_path)
    w.write(ev(0))
    w.write(ev(3600))                      # next UTC hour → previous file rotated
    w.close()
    assert len(list(tmp_path.rglob("*.sha256"))) >= 1


def test_corrupted_file_is_detected(tmp_path: Path) -> None:
    es, errors = impl("src.marketdata.event_store"), impl("src.common.errors")
    w = _writer(tmp_path)
    w.write(ev(0))
    w.write(ev(3600))
    w.close()
    sealed = next(p for p in tmp_path.rglob("*.gz"))
    sealed.write_bytes(sealed.read_bytes()[:-4] + b"XXXX")
    with pytest.raises((errors.TAError, ValueError)):
        list(es.read_events([sealed]))


def test_gaps_are_recorded_as_events(tmp_path: Path) -> None:
    es = impl("src.marketdata.event_store")
    w = _writer(tmp_path)
    w.write_gap("hyperliquid", "BTC", "l2Book", T0, T0 + timedelta(seconds=30))
    w.close()
    (gap,) = list(es.read_events(sorted(tmp_path.rglob("*.jsonl*"))))
    assert gap.channel == "gap"


async def test_replay_feed_yields_in_recv_order_and_never_rewinds_clock(tmp_path: Path) -> None:
    rf, clock_mod = impl("src.marketdata.replay_feed"), impl("src.common.clock")
    w = _writer(tmp_path)
    for e in (ev(0, recv_lag_ms=900), ev(0.5, recv_lag_ms=10), ev(1.0)):
        w.write(e)
    w.close()
    clock = clock_mod.ReplayClock(T0)
    seen = [e async for e in rf.ReplayFeed(sorted(tmp_path.rglob("*.jsonl*")), clock).stream()]
    assert [e.recv_ts for e in seen] == sorted(e.recv_ts for e in seen)
    assert clock.now() == seen[-1].recv_ts
