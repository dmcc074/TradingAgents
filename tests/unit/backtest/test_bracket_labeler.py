"""Bracket outcome labels for calibration and Brier (spec 01 §2.4). Same-bar stop and TP → LOSS (conservative)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from specs.schemas import Direction
from tests.conftest import T0, impl

S, TP, C = 0.0042, 0.0084, 0.0011


def _bar(i: int, o: float, h: float, lo: float, c: float):
    t = impl("src.state.types")
    open_ts = T0 + timedelta(minutes=5 * i)
    return t.Bar("BTC", 300, open_ts, open_ts + timedelta(minutes=5), o, h, lo, c, 1.0, 0.5, 10, 0,
                 open_ts + timedelta(minutes=4), open_ts + timedelta(minutes=4))


def _label(side: Direction, bars, horizon: int = 12):
    return impl("src.backtest.bracket_labeler").label_bracket(side=side, entry_px=100.0, stop_frac=S, tp_frac=TP,
                                                              horizon_bars=horizon, future_bars=bars, cost_frac=C)


def test_take_profit_hit_is_a_win_worth_b_r() -> None:
    out = _label(Direction.LONG, [_bar(0, 100, 100.3, 99.9, 100.2), _bar(1, 100.2, 100.9, 100.1, 100.8)])
    assert out.label == 1 and out.exit_reason == "tp" and out.bars_used == 2
    assert out.r_multiple == pytest.approx((TP - C) / (S + C))


def test_stop_hit_is_minus_one_r() -> None:
    out = _label(Direction.LONG, [_bar(0, 100, 100.1, 99.5, 99.6)])
    assert out.label == 0 and out.exit_reason == "stop" and out.r_multiple == pytest.approx(-1.0)


def test_same_bar_stop_and_tp_counts_as_loss() -> None:
    out = _label(Direction.LONG, [_bar(0, 100, 101.0, 99.0, 100.0)])
    assert out.label == 0 and out.exit_reason == "stop"


def test_short_is_mirrored() -> None:
    out = _label(Direction.SHORT, [_bar(0, 100, 100.1, 99.1, 99.2)])
    assert out.label == 1 and out.exit_reason == "tp"


def test_time_exit_labels_by_net_return() -> None:
    bars = [_bar(i, 100, 100.3, 99.8, 100.25) for i in range(3)]
    out = _label(Direction.LONG, bars, horizon=3)
    assert out.exit_reason == "time" and out.label == 1            # +25 bp > 11 bp costs
    flat = _label(Direction.LONG, [_bar(i, 100, 100.3, 99.8, 100.05) for i in range(3)], horizon=3)
    assert flat.label == 0                                         # +5 bp < costs


def test_unresolved_with_too_few_bars_is_incomplete() -> None:
    out = _label(Direction.LONG, [_bar(0, 100, 100.1, 99.9, 100.0)], horizon=12)
    assert out.exit_reason == "incomplete" and out.label is None


def test_flat_has_no_label() -> None:
    with pytest.raises(ValueError):
        _label(Direction.FLAT, [])


async def test_random_control_is_seeded_and_labelled() -> None:
    controls, clock = impl("src.backtest.controls"), impl("src.common.clock")
    from tests.conftest import make_envelope

    env = make_envelope()
    a = await controls.RandomReflex(seed=1, clock=clock.ReplayClock(T0)).decide(env)
    b = await controls.RandomReflex(seed=1, clock=clock.ReplayClock(T0)).decide(env)
    assert a.source == "random_control" and a.model_dump() == b.model_dump()
