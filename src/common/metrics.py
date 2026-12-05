"""In-process metrics (02 §7.2). Aggregated per minute bucket and flushed to the journal."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from src.common.journal import Journal


@dataclass
class _Agg:
    count: int = 0
    total: float = 0.0
    lo: float = float("inf")
    hi: float = float("-inf")
    last: float = 0.0

    def add(self, v: float) -> None:
        self.count += 1
        self.total += v
        self.lo = min(self.lo, v)
        self.hi = max(self.hi, v)
        self.last = v


@dataclass
class Metrics:
    _aggs: dict[tuple[str, str], _Agg] = field(default_factory=lambda: defaultdict(_Agg))

    @staticmethod
    def _labels(labels: dict[str, str]) -> str:
        return ",".join(f"{k}={labels[k]}" for k in sorted(labels))

    def observe(self, name: str, value: float, **labels: str) -> None:
        self._aggs[(name, self._labels(labels))].add(float(value))

    def incr(self, name: str, by: int = 1, **labels: str) -> None:
        self._aggs[(name, self._labels(labels))].add(float(by))

    def get(self, name: str, **labels: str) -> _Agg | None:
        return self._aggs.get((name, self._labels(labels)))

    async def flush(self, journal: "Journal", now: datetime | None = None) -> None:
        bucket = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M")
        for (name, labels), a in list(self._aggs.items()):
            if a.count:
                journal.upsert_metric(name, labels, bucket, a.count, a.total, a.lo, a.hi, a.last)
        self._aggs.clear()
