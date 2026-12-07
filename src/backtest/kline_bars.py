"""Offline Kline → Bar adapter (specs/05_w0_structure_grid.md §2).

src/marketdata may not import src.state (recorder boundary), so the conversion lives on the backtest side.
"""

from __future__ import annotations

from typing import Sequence

from src.marketdata.binance_history import Kline
from src.state.types import Bar


def to_bars(klines: Sequence[Kline], symbol: str, interval_s: int) -> list[Bar]:
    # big_prints is unknown from klines and is never invented; offline bars have no receive time.
    return [Bar(symbol, interval_s, k.open_ts, k.close_ts, k.open, k.high, k.low, k.close, k.volume,
                k.taker_buy_volume, k.trade_count, 0, k.close_ts, k.close_ts) for k in klines]
