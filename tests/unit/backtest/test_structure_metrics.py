"""W0 metrics, verdicts and report (specs/06_w0_implementation_plan.md T5-T6)."""

from __future__ import annotations

from datetime import timedelta

import numpy as np
import pytest

from tests.conftest import T0, impl


def _cost(name: str = "c", entry: float = 10.0, tp: float = 10.0, stop: float = 20.0, time: float = 20.0):
    return impl("src.backtest.structure_grid").CostCase(name, entry, tp, stop, time)


def test_net_r_per_path() -> None:
    sg = impl("src.backtest.structure_grid")
    cost, stop, tp = _cost(), 0.01, 0.02
    reasons = np.array([sg.STOP, sg.TP, sg.TIME], dtype=np.int8)
    entry = np.array([100.0, 100.0, 100.0])
    exit_ = np.array([100.0 * (1 - stop), 100.0 * (1 + tp), 100.5])
    r = sg.net_r(reasons, exit_, entry, long=True, stop_frac=stop, cost=cost)
    unit = stop + (10 + 20) / 1e4
    assert r[0] == pytest.approx(-1.0, abs=1e-12)                       # a stop-out is exactly -1 R
    assert r[1] == pytest.approx((tp - (10 + 10) / 1e4) / unit)
    assert r[2] == pytest.approx((0.005 - (10 + 20) / 1e4) / unit)
    short = sg.net_r(np.array([sg.STOP], dtype=np.int8), np.array([100.0 * (1 + stop)]), np.array([100.0]),
                     long=False, stop_frac=stop, cost=cost)
    assert short[0] == pytest.approx(-1.0, abs=1e-12)


def test_tp_r_negative_when_costs_exceed_tp() -> None:
    sg = impl("src.backtest.structure_grid")
    cell = sg.Cell("long", 42, 2.0, 12)                                  # TP 84 bp vs 162 bp round trip
    assert sg.tp_r(cell, _cost(entry=81, tp=81, stop=81, time=81)) < 0


def test_hand_worked_cell() -> None:
    sg = impl("src.backtest.structure_grid")
    r = np.array([2.0] * 4 + [-1.0] * 6)
    reasons = np.array([sg.TP] * 4 + [sg.STOP] * 6, dtype=np.int8)
    halves = np.array(["2024H1"] * 10)
    res = sg.summarize("BTC", sg.Cell("long", 100, 2.0, 12), _cost(), r, reasons, halves,
                       np.ones(10, dtype=bool), dropped_gap=1, dropped_incomplete=2)
    assert (res.n, res.n_ind, res.dropped_gap, res.dropped_incomplete) == (10, 10, 1, 2)
    assert res.win_rate == pytest.approx(0.4)
    assert res.b == pytest.approx(2.0)
    assert res.p_be == pytest.approx(1 / 3)
    assert res.lift_needed == pytest.approx(1 / 3 + 0.03 - 0.4)
    assert res.ev_r == pytest.approx(0.2)
    assert (res.pct_tp, res.pct_stop, res.pct_time) == (pytest.approx(0.4), pytest.approx(0.6), 0.0)


def test_independent_mask_spacing_and_determinism() -> None:
    sg = impl("src.backtest.structure_grid")
    entries = np.array([1, 7, 13, 19, 25, 31, 37, 43, 49])
    m = sg.independent_mask(entries, horizon=12)
    picked = entries[m]
    assert picked.tolist() == [1, 13, 25, 37, 49]
    assert np.all(np.diff(picked) >= 12)
    assert sg.independent_mask(entries, horizon=12).tolist() == m.tolist()


def test_wilson_and_bootstrap_seeded() -> None:
    sg = impl("src.backtest.structure_grid")
    lo, hi = sg.wilson(40, 100)
    assert lo < 0.40 < hi and lo == pytest.approx(0.3094, abs=1e-3) and hi == pytest.approx(0.4980, abs=1e-3)
    vals = np.random.default_rng(1).normal(0.1, 1.0, 300)
    a, b = sg.bootstrap_mean_ci(vals, seed=7), sg.bootstrap_mean_ci(vals, seed=7)
    assert a == b and a[0] < vals.mean() < a[1]


def _res(sg, **kw):
    base = dict(symbol="ALL", cell=sg.Cell("long", 100, 2.0, 48), cost="uk_spot_limit", n=1000, n_ind=250,
                pct_tp=0.3, pct_stop=0.5, pct_time=0.2, win_rate=0.4, win_ci=(0.35, 0.45), tp_r=1.2, b=1.5,
                p_be=0.4, lift_needed=0.04, ev_r=-0.1, ev_ci=(-0.2, 0.0),
                halves=(("2024H1", 60, 0.41, 0.03), ("2024H2", 60, 0.40, 0.04)), dropped_gap=0,
                dropped_incomplete=0, drift_dominated=False)
    base.update(kw)
    return sg.CellResult(**base)


def test_verdicts() -> None:
    sg = impl("src.backtest.structure_grid")
    assert sg.verdict(_res(sg)) == "CANDIDATE"
    assert sg.verdict(_res(sg, tp_r=-0.1)) == "INFEASIBLE"
    assert sg.verdict(_res(sg, lift_needed=0.11)) == "INFEASIBLE"
    assert sg.verdict(_res(sg, n_ind=150)) == "MARGINAL"
    assert sg.verdict(_res(sg, halves=(("2024H1", 60, 0.41, 0.03), ("2024H2", 60, 0.30, 0.14)))) == "MARGINAL"
    assert sg.verdict(_res(sg, halves=(("2024H1", 60, 0.41, 0.03),))) == "MARGINAL"   # one half: no stability
    assert sg.verdict(_res(sg, drift_dominated=True)) == "MARGINAL"
    assert sg.verdict(_res(sg, lift_needed=0.07)) == "MARGINAL"
    assert "GO" not in {sg.verdict(_res(sg, lift_needed=x)) for x in (-0.5, 0.0, 0.05, 0.2)}


def test_drift_flag_pairs_long_and_short() -> None:
    sg = impl("src.backtest.structure_grid")
    long_ = _res(sg, win_rate=0.50)
    short = _res(sg, cell=sg.Cell("short", 100, 2.0, 48), win_rate=0.40)
    out = sg.flag_drift([long_, short])
    assert all(r.drift_dominated for r in out)
    calm = sg.flag_drift([_res(sg, win_rate=0.42), _res(sg, cell=sg.Cell("short", 100, 2.0, 48), win_rate=0.40)])
    assert not any(r.drift_dominated for r in calm)


# ----------------------------------------------------------------------------- end-to-end + rendering
def _walk(symbol: str, n: int, seed: int):
    t = impl("src.state.types")
    rng = np.random.default_rng(seed)
    c = 100.0 * np.exp(np.cumsum(rng.normal(0, 0.004, n)))
    o = np.concatenate([[100.0], c[:-1]])
    w = np.abs(rng.normal(0, 0.002, n))
    out = []
    for i in range(n):
        ts = T0 + timedelta(minutes=5 * i)
        out.append(t.Bar(symbol, 300, ts, ts + timedelta(minutes=5), float(o[i]), float(max(o[i], c[i]) * (1 + w[i])),
                         float(min(o[i], c[i]) * (1 - w[i])), float(c[i]), 1.0, 0.5, 1, 0, ts, ts))
    return out


@pytest.fixture(scope="module")
def grid():
    sg = impl("src.backtest.structure_grid")
    bars = {"BTC": _walk("BTC", 6000, 1), "ETH": _walk("ETH", 6000, 2)}
    cells = sg.make_cells(stops_bp=(50, 200), ratios=(2.0,), horizons=(12, 48))
    costs = [_cost("toy_market", 81, 81, 81, 81), _cost("toy_perp", 6, 6, 6, 6)]
    return sg, sg.run_grid(bars, cells, costs, stride=6, seed=0)


def test_run_grid_shapes(grid) -> None:
    sg, g = grid
    assert {r.symbol for r in g.results} == {"BTC", "ETH", "ALL"}
    assert len(g.results) == 3 * 2 * 2 * 2 * 2                          # symbols × sides × stops × horizons × costs
    for r in g.results:
        assert r.verdict in {"CANDIDATE", "MARGINAL", "INFEASIBLE"}
        if r.symbol == "ALL":
            parts = [x for x in g.results if x.symbol != "ALL" and (x.cell, x.cost) == (r.cell, r.cost)]
            assert r.n == sum(p.n for p in parts) and r.n_ind == sum(p.n_ind for p in parts)


def test_report_deterministic(grid) -> None:
    sg, g = grid
    meta = {"symbols": "BTC,ETH", "months": "toy", "bars": 12000, "gaps": 0, "digest": "deadbeef", "stride": 6}
    md1, csv1 = sg.render_markdown(g, meta), sg.render_csv(g)
    g2 = sg.run_grid({"BTC": _walk("BTC", 6000, 1), "ETH": _walk("ETH", 6000, 2)},
                     sg.make_cells(stops_bp=(50, 200), ratios=(2.0,), horizons=(12, 48)),
                     [_cost("toy_market", 81, 81, 81, 81), _cost("toy_perp", 6, 6, 6, 6)], stride=6, seed=0)
    assert sg.render_markdown(g2, meta) == md1 and sg.render_csv(g2) == csv1
    assert csv1.splitlines()[0].startswith("symbol,side,stop_bp,tp_ratio,horizon_bars,cost")


def test_report_has_caveats_and_never_says_go(grid) -> None:
    sg, g = grid
    md = sg.render_markdown(g, {"symbols": "BTC,ETH", "months": "toy", "bars": 1, "gaps": 0, "digest": "x",
                                "stride": 6})
    for needle in ("proxy", "100 % fill", "drift", "not executable under L1", "cells tested"):
        assert needle in md, needle
    assert "GO" not in md.replace("GOOD", "").split()


def test_tp_below_cost_renders_as_tp_lt_0_not_a_lift(grid) -> None:
    sg, g = grid
    md = sg.render_markdown(g, {"symbols": "x", "months": "x", "bars": 1, "gaps": 0, "digest": "x", "stride": 6})
    section = md.split("### toy_market")[1].split("###")[0]
    rows = {r.cell.stop_bp: r for r in g.results if r.symbol == "ALL" and r.cost == "toy_market"
            and r.cell.side == "long" and r.cell.horizon == 12}
    assert rows[50].tp_r <= 0 and "TP<0 I" in section          # 100 bp TP vs 162 bp round trip
    assert "+103.0" not in md
