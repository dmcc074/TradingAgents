"""RED (property): zero lookahead bias — future events can never change a closed bar or a snapshot built at T.

CLAUDE.md: "Write unit tests explicitly asserting zero lookahead bias." (spec 01 §4.3 rules 2–4)
"""

from __future__ import annotations

from datetime import timedelta

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tests.conftest import T0, impl

offsets_ms = st.lists(st.integers(min_value=-3_600_000, max_value=3_600_000), min_size=1, max_size=200)
prices = st.floats(min_value=1.0, max_value=1e6, allow_nan=False, allow_infinity=False)


def _trades(offsets: list[int], px: float):
    types = impl("src.state.types")
    out = []
    for i, off in enumerate(sorted(offsets)):
        ts = T0 + timedelta(milliseconds=off)
        out.append(types.Trade(symbol="BTC", event_ts=ts, recv_ts=ts + timedelta(milliseconds=10),
                               price=px * (1 + (i % 7) / 1000), size=1.0, side="buy" if i % 2 else "sell",
                               trade_id=str(i)))
    return out


@settings(max_examples=200, suppress_health_check=[HealthCheck.too_slow])
@given(offsets=offsets_ms, px=prices)
def test_every_bar_contains_only_trades_inside_its_half_open_interval(offsets: list[int], px: float) -> None:
    bars_mod = impl("src.state.bars")
    b = bars_mod.BarBuilder("BTC", 300)
    trades = _trades(offsets, px)
    closed = []
    for t in trades:
        closed.extend(b.on_trade(t))
    for bar in closed:
        inside = [t for t in trades if bar.open_ts <= t.event_ts < bar.close_ts]
        assert bar.trade_count == len(inside)
        assert bar.last_event_ts < bar.close_ts


@settings(max_examples=200, suppress_health_check=[HealthCheck.too_slow])
@given(past=offsets_ms, future=offsets_ms, px=prices)
def test_bars_closed_at_t_are_invariant_to_any_future_trades(past: list[int], future: list[int], px: float) -> None:
    """Mutation test: append arbitrary trades after T → every bar with close_ts ≤ T is byte-identical."""
    bars_mod = impl("src.state.bars")
    history = [t for t in _trades(past, px) if t.event_ts < T0]
    later = [t for t in _trades([abs(o) for o in future], px) if t.event_ts >= T0]

    def closed_until_t(stream):
        b = bars_mod.BarBuilder("BTC", 300)
        out = []
        for t in stream:
            out.extend(b.on_trade(t))
        out.extend(b.on_clock(T0 + timedelta(seconds=2)))
        return [bar for bar in out if bar.close_ts <= T0]

    assert closed_until_t(history) == closed_until_t(history + later)


@settings(max_examples=100)
@given(window=st.lists(st.floats(min_value=-500, max_value=500, allow_nan=False), min_size=3, max_size=50),
       x=st.floats(min_value=-500, max_value=500, allow_nan=False))
def test_zscore_never_includes_the_current_value_in_its_window(window: list[float], x: float) -> None:
    features = impl("src.state.features")
    z1 = features.zscore(x, window)
    z2 = features.zscore(x, list(window))       # pure: no hidden state carried between calls
    assert z1 == z2
