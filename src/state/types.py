"""Typed market state (02 §5.4). Frozen dataclasses: closed data is immutable."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Mapping


@dataclass(frozen=True)
class Trade:
    symbol: str
    event_ts: datetime
    recv_ts: datetime
    price: float
    size: float
    side: Literal["buy", "sell"]          # taker side
    trade_id: str


@dataclass(frozen=True)
class BookLevel:
    price: float
    size: float


@dataclass(frozen=True)
class BookSnapshot:
    symbol: str
    event_ts: datetime
    recv_ts: datetime
    bids: tuple[BookLevel, ...]           # descending price
    asks: tuple[BookLevel, ...]           # ascending price

    @property
    def best_bid(self) -> float | None:
        return self.bids[0].price if self.bids else None

    @property
    def best_ask(self) -> float | None:
        return self.asks[0].price if self.asks else None

    @property
    def mid(self) -> float | None:
        if not self.bids or not self.asks:
            return None
        return (self.bids[0].price + self.asks[0].price) / 2.0


@dataclass(frozen=True)
class AssetCtx:
    symbol: str
    event_ts: datetime
    recv_ts: datetime
    funding_1h: float                     # Hyperliquid funding rate per hour (fraction)
    open_interest: float
    mark_px: float
    oracle_px: float


@dataclass(frozen=True)
class Bar:
    symbol: str
    interval_s: int
    open_ts: datetime
    close_ts: datetime                    # exclusive end: the bar covers [open_ts, close_ts)
    open: float
    high: float
    low: float
    close: float
    volume: float
    taker_buy_volume: float
    trade_count: int
    big_prints: int
    last_event_ts: datetime
    last_recv_ts: datetime


@dataclass(frozen=True)
class FeatureValue:
    name: str                             # "<group>:<block>.<field>"; group drives staleness checks
    value: float | int | str
    event_ts: datetime
    recv_ts: datetime


@dataclass(frozen=True)
class FeatureSet:
    symbol: str
    as_of_ts: datetime
    values: Mapping[str, FeatureValue]


@dataclass(frozen=True)
class PositionView:
    side: Literal["flat", "long", "short"]
    upnl_r: float
    bars_held: int


FLAT_POSITION = PositionView("flat", 0.0, 0)
