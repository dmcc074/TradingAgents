"""W0d buy-and-hold benchmark (specs/08_w0d_long_history_benchmark.md T1-T3)."""

from __future__ import annotations

from datetime import timedelta

import numpy as np
import pytest

from tests.conftest import T0, impl
from tests.unit.backtest.test_structure_metrics import _cost, _walk


def _bars(rows):
    t = impl("src.state.types")
    out = []
    for i, (o, h, lo, c) in enumerate(rows):
        ts = T0 + timedelta(minutes=5 * i)
        out.append(t.Bar("BTC", 300, ts, ts + timedelta(minutes=5), o, h, lo, c, 1.0, 0.5, 1, 0, ts, ts))
    return out


def test_hold_returns_exact_net() -> None:
    sg = impl("src.backtest.structure_grid")
    arr = sg.BarArrays.from_bars(_bars([(100, 101, 99, 100), (100, 102, 99, 101), (101, 103, 100, 102),
                                        (102, 104, 101, 103), (103, 104, 102, 103.5)]))
    cost = _cost(entry=10, tp=10, stop=20, time=30)
    got = sg.hold_returns(arr, np.array([1, 2]), horizon=3, cost=cost)
    assert got[0] == pytest.approx(103 / 100 - 1 - (10 + 30) / 1e4)        # open[1] → close[3]
    assert got[1] == pytest.approx(103.5 / 101 - 1 - (10 + 30) / 1e4)      # open[2] → close[4]


def test_hold_equals_bracket_time_exit_when_no_barrier_touched() -> None:
    sg = impl("src.backtest.structure_grid")
    bars = _walk("BTC", 400, 4)
    arr = sg.BarArrays.from_bars(bars)
    e = np.arange(1, 300)
    cost = _cost(entry=10, tp=10, stop=20, time=20)
    hits = sg.first_hits(arr, e, long=True, stop_frac=0.5, tp_frac=1.0, max_h=12)   # barriers never reached
    reason, exit_px, _ = sg.classify(arr, e, hits, 12)
    assert set(reason.tolist()) == {sg.TIME}
    net = sg.net_ret(reason, exit_px, sg.entry_prices(arr, e), long=True, cost=cost)
    np.testing.assert_allclose(net, sg.hold_returns(arr, e, horizon=12, cost=cost), rtol=0, atol=1e-15)


def test_net_r_is_net_ret_over_unit() -> None:
    sg = impl("src.backtest.structure_grid")
    reasons = np.array([sg.STOP, sg.TP, sg.TIME], dtype=np.int8)
    entry, exit_ = np.full(3, 100.0), np.array([99.0, 102.0, 100.4])
    cost = _cost()
    ret = sg.net_ret(reasons, exit_, entry, long=True, cost=cost)
    r = sg.net_r(reasons, exit_, entry, long=True, stop_frac=0.01, cost=cost)
    np.testing.assert_allclose(r, ret / (0.01 + (10 + 20) / 1e4))


def test_paired_excess_zero_when_bracket_equals_hold() -> None:
    sg = impl("src.backtest.structure_grid")
    rng = np.random.default_rng(3)
    ret = rng.normal(0.001, 0.02, 400)
    res = sg.summarize("BTC", sg.Cell("long", 100, 2.0, 12), _cost(), ret / 0.013, np.full(400, sg.TIME, np.int8),
                       np.array(["2024H1"] * 400), np.ones(400, bool), dropped_gap=0, dropped_incomplete=0,
                       ret=ret, hold=ret.copy())
    assert res.excess_bp == 0.0 and res.excess_ci == (0.0, 0.0) and res.beats_hold is False
    assert res.ev_bp == pytest.approx(ret.mean() * 1e4) and res.hold_ev_bp == pytest.approx(ret.mean() * 1e4)


def test_paired_excess_positive_when_stop_cuts_crashes() -> None:
    sg = impl("src.backtest.structure_grid")
    rng = np.random.default_rng(5)
    hold = rng.normal(0.0, 0.01, 400)
    hold[::10] = -0.08                                   # crashes the bracket stops out of at -2 %
    ret = np.where(hold < -0.02, -0.02, hold)
    res = sg.summarize("BTC", sg.Cell("long", 200, 2.0, 12), _cost(), ret / 0.023, np.full(400, sg.TIME, np.int8),
                       np.array(["2024H1"] * 400), np.ones(400, bool), dropped_gap=0, dropped_incomplete=0,
                       ret=ret, hold=hold, seed=1)
    assert res.excess_bp > 0 and res.excess_ci[0] > 0 and res.beats_hold is True
    again = sg.summarize("BTC", sg.Cell("long", 200, 2.0, 12), _cost(), ret / 0.023, np.full(400, sg.TIME, np.int8),
                         np.array(["2024H1"] * 400), np.ones(400, bool), dropped_gap=0, dropped_incomplete=0,
                         ret=ret, hold=hold, seed=1)
    assert again.excess_ci == res.excess_ci


@pytest.fixture(scope="module")
def grid():
    sg = impl("src.backtest.structure_grid")
    bars = {"BTC": _walk("BTC", 6000, 1), "ETH": _walk("ETH", 6000, 2)}
    cells = sg.make_cells(stops_bp=(50, 200), ratios=(2.0,), horizons=(12, 48))
    return sg, sg.run_grid(bars, cells, [_cost("toy", 6, 6, 6, 6)], stride=6, seed=0)


def test_grid_fills_benchmark_on_long_rows_only(grid) -> None:
    sg, g = grid
    for r in g.results:
        if r.cell.side == "long":
            assert r.hold_ev_bp == r.hold_ev_bp and r.beats_hold in (True, False)
            assert r.excess_bp == pytest.approx(r.ev_bp - r.hold_ev_bp)
        else:
            assert r.hold_ev_bp != r.hold_ev_bp and r.beats_hold is None
    pooled = [r for r in g.results if r.symbol == "ALL" and r.cell.side == "long"]
    same_h = {}
    for r in pooled:                                     # hold depends only on (horizon, cost), not on the bracket
        same_h.setdefault((r.cell.horizon, r.cost), set()).add(round(r.hold_ev_bp, 9))
    assert all(len(v) == 1 for v in same_h.values())


def test_report_benchmark_section_and_csv(grid) -> None:
    sg, g = grid
    meta = {"symbols": "x", "months": "x", "bars": 1, "gaps": 0, "digest": "x", "stride": 6}
    md = sg.render_markdown(g, meta)
    assert "## Bracket vs buy-and-hold (long, pooled)" in md
    assert "brackets mostly cut exposure" in md
    section = md.split("## Bracket vs buy-and-hold")[1].split("\n## ")[0]
    assert "excess CI above 0:" in section and "below 0:" in section
    csv = sg.render_csv(g).splitlines()
    head = csv[0].split(",")
    for col in ("ev_bp", "hold_ev_bp", "excess_bp", "excess_lo", "excess_hi", "beats_hold"):
        assert col in head
    assert head[-1] == "halves"
    i = head.index("beats_hold")
    for row in csv[1:]:
        f = row.split(",")
        assert (f[i] == "") == (f[1] == "short")
    assert sg.render_markdown(g, meta) == md
