"""R1 regime timing core (specs/10 rules and pass criteria; specs/11 §1-3 T2-T5)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import pytest

from tests.conftest import impl


# ----------------------------------------------------------------------------- T2 rules + timing
def test_sma_rules_and_warmup() -> None:
    rt = impl("src.backtest.regime_timing")
    close = np.concatenate([np.full(200, 100.0), [99.0, 150.0]])
    s200 = rt.signal("sma200", close)
    assert np.isnan(s200[:199]).all() and s200[199] == 0.0      # 100 > mean(100…) is False
    assert s200[200] == 0.0                                       # 99 below the average
    assert s200[201] == 1.0                                       # 150 above
    s100 = rt.signal("sma100", close)
    assert np.isnan(s100[:99]).all() and not np.isnan(s100[99])


def test_golden_cross_day() -> None:
    rt = impl("src.backtest.regime_timing")
    close = np.concatenate([np.full(200, 100.0), np.linspace(100, 130, 60)])
    g = rt.signal("golden", close)
    assert np.isnan(g[:199]).all()
    sma50 = np.convolve(close, np.ones(50) / 50, "valid")[150:]
    sma200 = np.convolve(close, np.ones(200) / 200, "valid")
    expect = (sma50 > sma200).astype(float)
    np.testing.assert_array_equal(g[199:], expect)
    assert g[-1] == 1.0


def test_tsmom_sign() -> None:
    rt = impl("src.backtest.regime_timing")
    close = np.concatenate([np.full(365, 100.0), [101.0, 99.0, 100.0]])
    s = rt.signal("tsmom", close)
    assert np.isnan(s[:365]).all()
    assert s[365:].tolist() == [1.0, 0.0, 0.0]                    # 100/100 − 1 = 0 is not > 0


def test_unknown_rule_rejected() -> None:
    rt = impl("src.backtest.regime_timing")
    with pytest.raises(ValueError):
        rt.signal("sma150", np.ones(300))


@pytest.mark.parametrize("rule", ["sma200", "sma100", "golden", "tsmom"])
def test_no_lookahead(rule: str) -> None:
    rt = impl("src.backtest.regime_timing")
    rng = np.random.default_rng(1)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.03, 500)))
    base_sig, base_pos = rt.signal(rule, close), rt.positions(rt.signal(rule, close))
    for t in (380, 420, 499):
        c2 = close.copy()
        c2[t] *= 3.0
        sig, pos = rt.signal(rule, c2), rt.positions(rt.signal(rule, c2))
        np.testing.assert_array_equal(sig[:t], base_sig[:t])           # the past never changes
        np.testing.assert_array_equal(pos[: t + 1], base_pos[: t + 1])  # pos[t] never sees close[t]


def test_positions_shift_by_one_day() -> None:
    rt = impl("src.backtest.regime_timing")
    pos = rt.positions(np.array([np.nan, 1.0, 0.0, 1.0]))
    assert np.isnan(pos[0]) and np.isnan(pos[1]) and pos[2:].tolist() == [1.0, 0.0]


# ----------------------------------------------------------------------------- T3 return accounting
def test_sleeve_returns_hand_worked() -> None:
    rt = impl("src.backtest.regime_timing")
    o = np.array([100.0, 102.0, 105.0, 104.0, 110.0])
    c = np.array([101.0, 104.0, 103.0, 108.0, 111.0])
    pos = np.array([0.0, 1.0, 1.0, 0.0, 0.0])
    leg = 8.0
    r = rt.sleeve_returns(o, c, pos, leg)
    k = 1 - leg / 1e4
    assert r[0] == 0.0
    assert r[1] == pytest.approx(k * (104 / 102) - 1)                  # enter at open (cost), earn intraday
    assert r[2] == pytest.approx((105 / 104) * (103 / 105) - 1)       # gap + intraday while long
    assert r[3] == pytest.approx((104 / 103) * k - 1)                  # exit at open: earn the gap, pay a leg
    assert r[4] == 0.0                                                  # flat: the gap belongs to nobody


def test_hold_pays_exactly_one_leg() -> None:
    rt = impl("src.backtest.regime_timing")
    o = np.array([100.0, 101.0, 102.0])
    c = np.array([101.0, 102.0, 103.0])
    r = rt.sleeve_returns(o, c, np.ones(3), 10.0)
    assert np.prod(1 + r) == pytest.approx((1 - 10 / 1e4) * 103 / 100)


def test_nan_positions_rejected() -> None:
    rt = impl("src.backtest.regime_timing")
    with pytest.raises(ValueError):
        rt.sleeve_returns(np.ones(3), np.ones(3), np.array([1.0, np.nan, 1.0]), 1.0)


def test_portfolio_monthly_rebalance_costs_crypto_only() -> None:
    rt = impl("src.backtest.regime_timing")
    days = [date(2024, 1, 30), date(2024, 1, 31), date(2024, 2, 1), date(2024, 2, 2)]
    o_a, c_a = np.array([100.0, 100.0, 200.0, 200.0]), np.array([100.0, 200.0, 200.0, 200.0])
    o_b, c_b = np.full(4, 50.0), np.full(4, 50.0)
    pos_a, pos_b = np.ones(4), np.zeros(4)
    leg = 10.0
    r = rt.portfolio_returns(days, [(o_a, c_a, pos_a), (o_b, c_b, pos_b)], leg)
    k = 1 - leg / 1e4
    # day 0: A pays its entry leg; B is cash
    v_a, v_b = 0.5 * k, 0.5
    assert r[0] == pytest.approx(v_a + v_b - 1)
    v_a *= 2.0                                                         # day 1: A doubles intraday
    tot1 = v_a + v_b
    assert r[1] == pytest.approx(tot1 / (0.5 * k + 0.5) - 1)
    # day 2 (first of Feb): rebalance at the open; only A's crypto sale is charged
    traded = v_a - tot1 / 2
    tot2 = tot1 - traded * leg / 1e4
    assert r[2] == pytest.approx(tot2 / tot1 - 1)
    assert r[3] == pytest.approx(0.0)


# ----------------------------------------------------------------------------- T4 metrics + bootstrap
def test_metrics_known_series() -> None:
    rt = impl("src.backtest.regime_timing")
    r = np.full(365, 0.001)
    m = rt.metrics(r)
    assert m.cagr == pytest.approx(1.001 ** 365 - 1)
    assert m.max_dd == 0.0 and np.isnan(m.sharpe) and m.vol == 0.0
    path = np.array([0.10, -0.50, 0.20, 0.0])
    m2 = rt.metrics(path)
    assert m2.max_dd == pytest.approx(0.5)                             # 1.1 → 0.55: −50 %
    r3 = np.array([0.01, -0.02, 0.03, -0.01])
    m3 = rt.metrics(r3)
    assert m3.sharpe == pytest.approx(r3.mean() / r3.std(ddof=1) * np.sqrt(365))
    assert m3.sortino == pytest.approx(r3.mean() / np.sqrt(np.mean(np.minimum(r3, 0) ** 2)) * np.sqrt(365))


def test_drawdown_counts_from_initial_equity() -> None:
    rt = impl("src.backtest.regime_timing")
    assert rt.metrics(np.array([-0.2, 0.1])).max_dd == pytest.approx(0.2)


def test_stationary_indices_reproducible_and_block_length() -> None:
    rt = impl("src.backtest.regime_timing")
    a = rt.stationary_indices(2000, mean_block=30, n_boot=200, seed=4)
    b = rt.stationary_indices(2000, mean_block=30, n_boot=200, seed=4)
    assert a.shape == (200, 2000) and (a == b).all() and a.min() >= 0 and a.max() < 2000
    breaks = (np.diff(a, axis=1) != 1) & ~((a[:, :-1] == 1999) & (a[:, 1:] == 0))
    assert 20 < 1 / breaks.mean() < 45                                 # mean block ≈ 30


def test_paired_deltas_zero_when_identical() -> None:
    rt = impl("src.backtest.regime_timing")
    r = np.random.default_rng(2).normal(0.001, 0.03, 800)
    idx = rt.stationary_indices(800, mean_block=30, n_boot=300, seed=1)
    ds, ddd = rt.paired_deltas(r, r.copy(), idx)
    assert (ds == 0).all() and (ddd == 0).all()
    assert rt.ci(ds) == (0.0, 0.0)


def test_paired_deltas_detect_a_crash_filter() -> None:
    rt = impl("src.backtest.regime_timing")
    rng = np.random.default_rng(3)
    hold = rng.normal(0.001, 0.02, 1500)
    hold[200:260] = -0.03                                              # a sustained bear
    hold[900:960] = -0.03
    rule = hold.copy()
    rule[205:260] = 0.0                                                # the filter steps aside after 5 days
    rule[905:960] = 0.0
    idx = rt.stationary_indices(1500, mean_block=30, n_boot=1000, seed=0)
    ds, ddd = rt.paired_deltas(rule, hold, idx)
    lo_s, _ = rt.ci(ds)
    lo_d, _ = rt.ci(ddd)
    assert lo_s > 0
    # resamples that miss both bears leave the two paths identical (Δ = 0 exactly), so the lower bound is 0:
    # the filter never deepens the drawdown and improves it in most resamples
    assert lo_d >= 0 and (ddd >= 0).all() and (ddd > 0).mean() > 0.9


def test_ci_is_bonferroni_by_default() -> None:
    rt = impl("src.backtest.regime_timing")
    v = np.arange(10001, dtype=float)
    lo, hi = rt.ci(v)
    assert lo == pytest.approx(np.quantile(v, 0.00625)) and hi == pytest.approx(np.quantile(v, 0.99375))


def test_loyo_removes_exactly_one_year() -> None:
    rt = impl("src.backtest.regime_timing")
    years = np.array([2020] * 100 + [2021] * 100 + [2022] * 100)
    rng = np.random.default_rng(5)
    hold = rng.normal(0, 0.02, 300)
    rule = hold.copy()
    rule[100:200] = 0.0
    out = rt.loyo(rule, hold, years)
    assert set(out) == {2020, 2021, 2022}
    keep = years != 2021
    assert out[2021][0] == pytest.approx(rt.metrics(rule[keep]).sharpe - rt.metrics(hold[keep]).sharpe)
    assert out[2021][0] == pytest.approx(0.0, abs=1e-12)               # identical once 2021 is out


# ----------------------------------------------------------------------------- T5 verdict
def _ds(**kw):
    rt = impl("src.backtest.regime_timing")
    base = dict(d_sharpe=0.3, d_maxdd=0.10, sharpe_ci=(0.05, 0.6), maxdd_ci=(0.02, 0.2),
                loyo={2019: (0.2, 0.05), 2020: (0.1, 0.02)})
    base.update(kw)
    return rt.DeltaStats(**base)


def test_verdict_clauses() -> None:
    rt = impl("src.backtest.regime_timing")
    coins = {"BTC": _ds(), "ETH": _ds()}
    assert rt.verdict(_ds(), coins)[0] == "PASSES"
    # clause 1 fails on both paths
    assert rt.verdict(_ds(sharpe_ci=(-0.1, 0.5), maxdd_ci=(-0.01, 0.2)), coins)[0] == "FAILS"
    # drawdown path: Sharpe CI includes 0 but ΔMaxDD CI > 0 and ΔSharpe ≥ 0
    dd_only = _ds(sharpe_ci=(-0.1, 0.5), d_sharpe=0.0)
    assert rt.verdict(dd_only, coins)[0] == "PASSES"
    assert rt.verdict(_ds(sharpe_ci=(-0.1, 0.5), d_sharpe=-0.01), coins)[0] == "FAILS"
    # clause 2: one coin goes the wrong way
    bad_coin = {"BTC": _ds(), "ETH": _ds(d_sharpe=-0.05, d_maxdd=-0.01)}
    assert rt.verdict(_ds(), bad_coin)[0] == "FAILS"
    # clause 2 fails on the Sharpe path but the drawdown path qualifies on its own terms (spec 10 §6): passes
    eth_dd_ok = {"BTC": _ds(), "ETH": _ds(d_sharpe=-0.05, d_maxdd=0.03)}
    assert rt.verdict(_ds(), eth_dd_ok)[0] == "PASSES"
    assert "drawdown" in rt.verdict(_ds(), eth_dd_ok)[1]
    # …unless the portfolio's ΔSharpe point estimate is negative (the drawdown path then fails clause 1)
    assert rt.verdict(_ds(d_sharpe=-0.01, sharpe_ci=(-0.2, 0.1)), eth_dd_ok)[0] == "FAILS"
    # clause 3: dropping one year flips the qualifying Δ
    assert rt.verdict(_ds(loyo={2019: (-0.01, -0.01), 2020: (0.1, 0.02)}), coins)[0] == "FAILS"
    v, why = rt.verdict(_ds(), coins)
    assert why and "GO" not in why.split()


# ----------------------------------------------------------------------------- run() end to end
@dataclass(frozen=True)
class _Day:
    day: date
    open: float
    close: float


def _series(seed: int, n: int = 1100, start: date = date(2017, 8, 17)):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0.0005, 0.03, n)))
    o = np.concatenate([[100.0], c[:-1]])
    return [_Day(start + timedelta(days=i), float(o[i]), float(c[i])) for i in range(n)]


def _cost(name: str, leg: float, hyp: bool = True):
    return impl("src.backtest.structure_grid").CostCase(name, leg, leg, leg, leg, hypothetical=hyp)


@pytest.fixture(scope="module")
def result():
    rt = impl("src.backtest.regime_timing")
    daily = {"BTC": _series(1), "ETH": _series(2)}
    costs = [_cost("hl_spot_maker_in", 6.5), _cost("hl_spot_taker", 8.0)]
    return rt, rt.run(daily, costs, end=date(2020, 8, 20), seed=0, n_boot=300)


def test_run_window_and_shapes(result) -> None:
    rt, res = result
    assert res.window[0] == date(2018, 8, 18)                          # first tradable day after the 365 d look-back
    assert res.window[1] == date(2020, 8, 20)
    assert set(res.verdicts) == set(rt.RULES)
    for (cost, strat, series), m in res.metrics.items():
        assert cost in {"hl_spot_maker_in", "hl_spot_taker"}
        assert strat in set(rt.RULES) | {"hold", "cash"}
        assert series in {"BTC", "ETH", "PORT"}
    assert res.metrics[("hl_spot_taker", "cash", "PORT")].cagr == 0.0
    assert res.supplementary_start == date(2018, 3, 5)                 # first SMA200 position day


def test_run_requires_identical_days() -> None:
    rt = impl("src.backtest.regime_timing")
    daily = {"BTC": _series(1), "ETH": _series(2)[1:]}
    with pytest.raises(ValueError):
        rt.run(daily, [_cost("hl_spot_taker", 8.0)], end=date(2020, 8, 20), seed=0, n_boot=50)


def test_run_deterministic(result) -> None:
    rt, res = result
    again = rt.run({"BTC": _series(1), "ETH": _series(2)},
                   [_cost("hl_spot_maker_in", 6.5), _cost("hl_spot_taker", 8.0)],
                   end=date(2020, 8, 20), seed=0, n_boot=300)
    assert again.verdicts == res.verdicts and again.deltas == res.deltas


def test_loyo_single_year_is_nan_and_fails_clause_3() -> None:
    rt = impl("src.backtest.regime_timing")
    r = np.random.default_rng(6).normal(0, 0.02, 50)
    out = rt.loyo(r, r, np.full(50, 2020))
    assert np.isnan(out[2020][0])
    assert rt.verdict(_ds(loyo=out), {"BTC": _ds(), "ETH": _ds()})[0] == "FAILS"
