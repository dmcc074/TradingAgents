"""Kline → Bar adapter (specs/06_w0_implementation_plan.md T2)."""

from __future__ import annotations

from datetime import timedelta

from tests.conftest import T0, impl


def test_to_bars_maps_every_field() -> None:
    bh, kb = impl("src.marketdata.binance_history"), impl("src.backtest.kline_bars")
    k = bh.Kline(T0, T0 + timedelta(minutes=5), 100.0, 101.0, 99.0, 100.5, 12.0, 5.0, 77)
    (b,) = kb.to_bars([k], "BTC", 300)
    assert (b.symbol, b.interval_s, b.open_ts, b.close_ts) == ("BTC", 300, k.open_ts, k.close_ts)
    assert (b.open, b.high, b.low, b.close, b.volume, b.taker_buy_volume, b.trade_count) == (
        100.0, 101.0, 99.0, 100.5, 12.0, 5.0, 77)
    assert b.big_prints == 0                                 # unknown offline: never invented
    assert b.last_event_ts == b.close_ts == b.last_recv_ts   # offline bars have no receive time
