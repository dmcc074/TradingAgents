"""RED: pure feature math with hand-computed values (02 §5.4 features.py)."""

from __future__ import annotations

import math
from datetime import timedelta

import pytest

from tests.conftest import T0, impl


def test_log_return_bp() -> None:
    f = impl("src.state.features")
    assert f.log_return_bp(100.0, 101.0) == pytest.approx(math.log(1.01) * 1e4)
    assert f.log_return_bp(100.0, 100.0) == 0.0


def test_ema_is_seeded_with_sma() -> None:
    f = impl("src.state.features")
    # n=3, α=0.5: seed = mean(1,2,3)=2; then 4 → 3.0; then 5 → 4.0
    assert f.ema([1.0, 2.0, 3.0, 4.0, 5.0], 3) == pytest.approx(4.0)


def test_realized_vol_annualised_from_1m_returns() -> None:
    f = impl("src.state.features")
    r = [0.001, -0.001, 0.001, -0.001]
    sd = math.sqrt(sum((x - 0.0) ** 2 for x in r) / 3)              # ddof=1, mean 0
    assert f.realized_vol_ann_pct(r) == pytest.approx(sd * math.sqrt(525600) * 100)


def test_atr_bp_uses_sma_of_true_range() -> None:
    types, f = impl("src.state.types"), impl("src.state.features")
    bars = []
    for i, (o, h, l, c) in enumerate([(100, 102, 99, 101), (101, 103, 100, 102), (102, 102, 98, 99)]):
        start = T0 + timedelta(minutes=5 * i)
        bars.append(types.Bar(symbol="BTC", interval_s=300, open_ts=start, close_ts=start + timedelta(minutes=5),
                              open=o, high=h, low=l, close=c, volume=1.0, taker_buy_volume=0.5, trade_count=1,
                              big_prints=0, last_event_ts=start, last_recv_ts=start))
    # TR: 3, max(3, |103-101|, |100-101|)=3, max(4, |102-102|, |98-102|)=4 → SMA = 10/3; / last close 99
    assert f.atr_bp(bars, n=3) == pytest.approx((10 / 3) / 99 * 1e4)


def test_order_book_imbalance_top5() -> None:
    types, f = impl("src.state.types"), impl("src.state.features")
    bids = [types.BookLevel(100 - i, 2.0) for i in range(6)]
    asks = [types.BookLevel(101 + i, 1.0) for i in range(6)]
    assert f.order_book_imbalance(bids, asks, levels=5) == pytest.approx((10 - 5) / (10 + 5))


def test_zscore_excludes_x_and_handles_flat_window() -> None:
    f = impl("src.state.features")
    assert f.zscore(3.0, [1.0, 2.0, 3.0]) == pytest.approx((3.0 - 2.0) / 1.0)
    assert f.zscore(5.0, [2.0, 2.0, 2.0]) == 0.0


def test_percentile_rank() -> None:
    f = impl("src.state.features")
    assert f.percentile_rank(3.0, [1.0, 2.0, 3.0, 4.0]) == 0.75
