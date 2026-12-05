"""RawEvent (Hyperliquid wire format, also used by synthetic fixtures) → typed state objects.

Per-item exchange times are clamped to the event's recv_ts: nothing can appear to come from the future.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from specs.schemas import RawEvent
from src.state.types import AssetCtx, BookLevel, BookSnapshot, Trade

UTC = timezone.utc


def _ts(ms: Any, cap: datetime) -> datetime:
    return min(datetime.fromtimestamp(int(ms) / 1000.0, UTC), cap)


def _levels(raw: list[dict[str, Any]] | None) -> tuple[BookLevel, ...]:
    return tuple(BookLevel(float(x["px"]), float(x["sz"])) for x in (raw or []) if x)


def trades_from(ev: RawEvent) -> list[Trade]:
    out = []
    for t in ev.payload.get("data", []):
        out.append(Trade(symbol=ev.symbol, event_ts=_ts(t["time"], ev.recv_ts), recv_ts=ev.recv_ts,
                         price=float(t["px"]), size=float(t["sz"]), side="buy" if t["side"] == "B" else "sell",
                         trade_id=str(t.get("tid", t.get("hash", "")))))
    return out


def book_from(ev: RawEvent) -> BookSnapshot:
    data = ev.payload["data"]
    if ev.channel == "bbo":
        bid, ask = data["bbo"]
        return BookSnapshot(ev.symbol, ev.event_ts, ev.recv_ts, _levels([bid] if bid else []),
                            _levels([ask] if ask else []))
    bids, asks = data["levels"]
    return BookSnapshot(ev.symbol, ev.event_ts, ev.recv_ts, _levels(bids), _levels(asks))


def ctx_from(ev: RawEvent) -> AssetCtx:
    c = ev.payload["ctx"]
    return AssetCtx(symbol=ev.symbol, event_ts=ev.event_ts, recv_ts=ev.recv_ts, funding_1h=float(c["funding"]),
                    open_interest=float(c["openInterest"]), mark_px=float(c["markPx"]),
                    oracle_px=float(c["oraclePx"]))
