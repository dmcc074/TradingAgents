"""Market-data feed protocol (02 §5.2). Shared by the recorder and the trader; no numpy, no Jev."""

from __future__ import annotations

from typing import AsyncIterator, Protocol

from specs.schemas import RawEvent


class MarketDataFeed(Protocol):
    def stream(self) -> AsyncIterator[RawEvent]:
        """Yield events until the connection ends. Ending or raising ConnectionError/OSError means
        "disconnected"; the caller decides whether to resubscribe."""
        ...
