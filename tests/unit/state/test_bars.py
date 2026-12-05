"""RED: trade-built bars — half-open intervals, grace close, immutable closed bars (02 ADR-0006)."""

from __future__ import annotations

from datetime import datetime, timedelta

from tests.conftest import T0, impl


def trade(ts: datetime, price: float, size: float = 1.0, side: str = "buy", tid: str | None = None):
    types = impl("src.state.types")
    return types.Trade(symbol="BTC", event_ts=ts, recv_ts=ts + timedelta(milliseconds=50), price=price, size=size,
                       side=side, trade_id=tid or ts.isoformat())


def builder():
    return impl("src.state.bars").BarBuilder("BTC", 300, close_grace_s=2.0)


def test_trade_exactly_at_bar_end_belongs_to_next_bar() -> None:
    b = builder()
    assert b.on_trade(trade(T0 - timedelta(minutes=5), 100.0)) == []
    assert b.on_trade(trade(T0 - timedelta(seconds=1), 101.0)) == []
    closed = b.on_trade(trade(T0, 105.0))                 # [T0-5m, T0) closes; this trade opens [T0, T0+5m)
    assert len(closed) == 1
    bar = closed[0]
    assert (bar.open_ts, bar.close_ts) == (T0 - timedelta(minutes=5), T0)
    assert (bar.open, bar.high, bar.low, bar.close) == (100.0, 101.0, 100.0, 101.0)
    assert bar.trade_count == 2


def test_quiet_market_closes_bar_after_grace() -> None:
    b = builder()
    b.on_trade(trade(T0 - timedelta(minutes=2), 100.0))
    assert b.on_clock(T0 + timedelta(seconds=1.9)) == []
    closed = b.on_clock(T0 + timedelta(seconds=2.0))
    assert [x.close_ts for x in closed] == [T0]


def test_late_trade_is_counted_and_never_applied() -> None:
    b = builder()
    b.on_trade(trade(T0 - timedelta(minutes=1), 100.0))
    (bar,) = b.on_trade(trade(T0 + timedelta(seconds=1), 100.5))
    b.on_trade(trade(T0 - timedelta(seconds=30), 500.0))  # belongs to the already-closed bar
    assert b.late_trades == 1
    assert bar.high == 100.0                               # closed bar is immutable


def test_taker_buy_volume_and_counts() -> None:
    b = builder()
    b.on_trade(trade(T0 - timedelta(minutes=4), 100.0, 2.0, "buy"))
    b.on_trade(trade(T0 - timedelta(minutes=3), 100.0, 3.0, "sell"))
    (bar,) = b.on_trade(trade(T0, 100.0))
    assert bar.volume == 5.0 and bar.taker_buy_volume == 2.0
