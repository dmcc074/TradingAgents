"""Clocks (02 §5.1). Runtime code never calls datetime.now() directly; it asks a Clock."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Protocol, runtime_checkable

from src.common.errors import ClockRegression

UTC = timezone.utc


@runtime_checkable
class Clock(Protocol):
    def now(self) -> datetime: ...


class LiveClock:
    """Wall clock, always timezone-aware UTC."""

    def now(self) -> datetime:
        return datetime.now(UTC)


class ReplayClock:
    """Deterministic clock driven by replayed events. Never moves backwards."""

    def __init__(self, start: datetime) -> None:
        if start.tzinfo is None:
            raise ValueError("ReplayClock requires a timezone-aware start")
        self._now = start.astimezone(UTC)

    def now(self) -> datetime:
        return self._now

    def advance_to(self, ts: datetime) -> None:
        ts = ts.astimezone(UTC)
        if ts < self._now:
            raise ClockRegression(f"replay clock cannot move backwards: {ts} < {self._now}")
        self._now = ts
