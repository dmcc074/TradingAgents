"""Deterministic identifiers (02 §5.1). Restarts and replays reproduce the same ids."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

Leg = Literal["entry", "stop", "tp", "exit"]


def decision_id_for(symbol: str, as_of_ts: datetime) -> UUID:
    """uuid5 over symbol and bar-close time: one decision per (symbol, bar), idempotent across restarts."""
    return uuid5(NAMESPACE_URL, f"{symbol}|{as_of_ts.astimezone(timezone.utc).isoformat()}")


def client_order_id(decision_id: UUID, leg: Leg) -> str:
    """Deterministic client order id; resubmits reuse it so the venue can deduplicate."""
    if leg not in ("entry", "stop", "tp", "exit"):
        raise ValueError(f"unknown order leg {leg!r}")
    return f"ta-{decision_id.hex[:24]}-{leg}"
