"""R1 long/flat regime timing (specs/10_r1_regime_timing_spec.md, specs/11_r1_architecture_plan.md). OFFLINE ONLY.

Four PRE-REGISTERED trend filters on daily closes, long or flat, versus buy-and-hold, with a paired stationary
bootstrap and the exact pass criteria of spec 10 §6. Nothing here is fitted or tunable: the windows are fixed in
spec 10 §3 and deliberately not exposed as parameters.

Timing: the signal at day t uses closes ≤ t; the position takes effect at the OPEN of day t+1 (``positions``).
Return of day t: (1 + pos[t−1]·gap_t)·(1 − cost_t)·(1 + pos[t]·intra_t) − 1, with gap_t = open_t/close_{t−1} − 1,
intra_t = close_t/open_t − 1 and one leg paid whenever the position changes (spec 11 §1).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Mapping, Protocol, Sequence

import numpy as np

RULES = ("sma200", "sma100", "golden", "tsmom")      # spec 10 §3 — fixed
DAYS_PER_YEAR = 365
BONFERRONI_ALPHA = 0.05 / len(RULES)                 # 98.75 % CIs (spec 10 §5)
MEAN_BLOCK = 30
N_BOOT = 5000
DECISION_COST = "hl_spot_taker"                      # spec 10 §6
_SD_FLOOR = 1e-12                                    # a constant series' float std is ~1e-18, not 0: treat as 0


class _Day(Protocol):
    day: date
    open: float
    close: float


# ----------------------------------------------------------------------------- rules (T2)
def _sma(close: np.ndarray, n: int) -> np.ndarray:
    out = np.full(close.shape, np.nan)
    if close.size >= n:
        out[n - 1:] = np.convolve(close, np.ones(n) / n, "valid")
    return out


def signal(rule: str, close: np.ndarray) -> np.ndarray:
    """1.0 long / 0.0 flat at day t from closes ≤ t; NaN while the look-back is incomplete."""
    close = np.asarray(close, dtype=np.float64)
    if rule in ("sma200", "sma100"):
        ma = _sma(close, 200 if rule == "sma200" else 100)
        lhs, rhs = close, ma
    elif rule == "golden":
        lhs, rhs = _sma(close, 50), _sma(close, 200)
    elif rule == "tsmom":
        lhs = close
        rhs = np.full(close.shape, np.nan)
        rhs[365:] = close[:-365]
    else:
        raise ValueError(f"unknown rule {rule!r}; the pre-registered rules are {RULES}")
    out = np.where(lhs > rhs, 1.0, 0.0)
    out[np.isnan(rhs) | np.isnan(lhs)] = np.nan
    return out


def positions(sig: np.ndarray) -> np.ndarray:
    """pos[t] = sig[t−1]: decided at the close of t−1, effective at the open of t."""
    pos = np.full(np.asarray(sig).shape, np.nan)
    pos[1:] = sig[:-1]
    return pos


# ----------------------------------------------------------------------------- returns (T3)
def sleeve_returns(open_: np.ndarray, close: np.ndarray, pos: np.ndarray, leg_bp: float) -> np.ndarray:
    """Daily returns of one long/flat sleeve. The sleeve starts flat, so a long first day pays one entry leg."""
    pos = np.asarray(pos, dtype=np.float64)
    if np.isnan(pos).any():
        raise ValueError("positions contain NaN (warm-up days must be outside the evaluation window)")
    prev = np.concatenate([[0.0], pos[:-1]])
    gap = np.zeros(pos.shape)
    gap[1:] = open_[1:] / close[:-1] - 1
    intra = close / open_ - 1
    cost = np.where(pos != prev, leg_bp / 1e4, 0.0)
    return (1 + prev * gap) * (1 - cost) * (1 + pos * intra) - 1


def portfolio_returns(days: Sequence[date], sleeves: Sequence[tuple[np.ndarray, np.ndarray, np.ndarray]],
                      leg_bp: float) -> np.ndarray:
    """Equal-weight sleeves, rebalanced at the open of each month's first day. Only crypto traded pays a leg."""
    k = len(sleeves)
    v = np.full(k, 1.0 / k)
    prev_pos = np.zeros(k)
    out = np.empty(len(days))
    total_prev = 1.0
    for t in range(len(days)):
        for i, (o, c, p) in enumerate(sleeves):
            if t > 0:
                v[i] *= 1 + prev_pos[i] * (o[t] / c[t - 1] - 1)
            if p[t] != prev_pos[i]:
                v[i] *= 1 - leg_bp / 1e4
        pos_t = np.array([p[t] for _, _, p in sleeves], dtype=np.float64)
        if t > 0 and days[t].month != days[t - 1].month:
            total = v.sum()
            traded = np.abs(total / k - v) * pos_t
            v[:] = (total - traded.sum() * leg_bp / 1e4) / k
        for i, (o, c, _) in enumerate(sleeves):
            v[i] *= 1 + pos_t[i] * (c[t] / o[t] - 1)
        total_now = v.sum()
        out[t] = total_now / total_prev - 1
        total_prev, prev_pos = total_now, pos_t
    return out


# ----------------------------------------------------------------------------- metrics + bootstrap (T4)
@dataclass(frozen=True)
class Metrics:
    cagr: float
    vol: float
    sharpe: float
    sortino: float
    max_dd: float
    calmar: float


def _sharpe(r: np.ndarray, axis: int = -1) -> np.ndarray:
    sd = r.std(axis=axis, ddof=1)
    ok = sd > _SD_FLOOR
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(ok, r.mean(axis=axis) / np.where(ok, sd, 1) * np.sqrt(DAYS_PER_YEAR), np.nan)


def _max_dd(r: np.ndarray, axis: int = -1) -> np.ndarray:
    eq = np.cumprod(1 + r, axis=axis)
    peak = np.maximum(np.maximum.accumulate(eq, axis=axis), 1.0)
    return np.max(1 - eq / peak, axis=axis)


def metrics(r: np.ndarray) -> Metrics:
    r = np.asarray(r, dtype=np.float64)
    years = r.size / DAYS_PER_YEAR
    growth = float(np.prod(1 + r))
    cagr = growth ** (1 / years) - 1 if years > 0 else float("nan")
    sd = float(r.std(ddof=1)) if r.size > 1 else float("nan")
    vol = 0.0 if sd <= _SD_FLOOR else sd * np.sqrt(DAYS_PER_YEAR)
    down = float(np.sqrt(np.mean(np.minimum(r, 0) ** 2)))
    sortino = float(r.mean() / down * np.sqrt(DAYS_PER_YEAR)) if down > 0 else float("nan")
    mdd = float(_max_dd(r))
    calmar = cagr / mdd if mdd > 0 else float("nan")
    return Metrics(float(cagr), vol, float(_sharpe(r)), sortino, mdd, float(calmar))


def stationary_indices(n: int, *, mean_block: int = MEAN_BLOCK, n_boot: int = N_BOOT, seed: int = 0) -> np.ndarray:
    """Politis–Romano stationary bootstrap indices (circular), shape (n_boot, n). One matrix per comparison: paired."""
    rng = np.random.default_rng(seed)
    p = 1.0 / mean_block
    idx = np.empty((n_boot, n), dtype=np.int32)
    idx[:, 0] = rng.integers(0, n, n_boot)
    new = rng.random((n_boot, n)) < p
    fresh = rng.integers(0, n, (n_boot, n))
    for t in range(1, n):
        idx[:, t] = np.where(new[:, t], fresh[:, t], (idx[:, t - 1] + 1) % n)
    return idx


def paired_deltas(r_rule: np.ndarray, r_hold: np.ndarray, idx: np.ndarray, *, chunk: int = 500
                  ) -> tuple[np.ndarray, np.ndarray]:
    """Per resample: ΔSharpe = rule − hold and ΔMaxDD = hold − rule (positive = the rule's drawdown is smaller)."""
    ds = np.empty(idx.shape[0])
    dd = np.empty(idx.shape[0])
    for s in range(0, idx.shape[0], chunk):
        block = idx[s:s + chunk]
        a, b = r_rule[block], r_hold[block]
        ds[s:s + chunk] = _sharpe(a) - _sharpe(b)
        dd[s:s + chunk] = _max_dd(b) - _max_dd(a)
    return ds, dd


def ci(values: np.ndarray, alpha: float = BONFERRONI_ALPHA) -> tuple[float, float]:
    v = np.asarray(values, dtype=np.float64)
    return (float(np.nanquantile(v, alpha / 2)), float(np.nanquantile(v, 1 - alpha / 2)))


def loyo(r_rule: np.ndarray, r_hold: np.ndarray, years: np.ndarray) -> dict[int, tuple[float, float]]:
    """Leave-one-year-out (ΔSharpe, ΔMaxDD) point estimates on the remaining days, concatenated."""
    out = {}
    for y in sorted(set(np.asarray(years).tolist())):
        keep = years != y
        if keep.sum() < 2:                       # a single-year sample cannot be checked: NaN fails clause 3
            out[int(y)] = (float("nan"), float("nan"))
            continue
        a, b = metrics(r_rule[keep]), metrics(r_hold[keep])
        out[int(y)] = (a.sharpe - b.sharpe, b.max_dd - a.max_dd)
    return out


# ----------------------------------------------------------------------------- verdict (T5)
@dataclass(frozen=True)
class DeltaStats:
    d_sharpe: float
    d_maxdd: float
    sharpe_ci: tuple[float, float]
    maxdd_ci: tuple[float, float]
    loyo: Mapping[int, tuple[float, float]] = field(default_factory=dict)


def verdict(port: DeltaStats, coins: Mapping[str, DeltaStats]) -> tuple[str, str]:
    """Spec 10 §6, applied to the 50/50 portfolio (clause 1, 3) and each coin (clause 2). Never says GO."""
    reasons = []
    paths = []
    if port.sharpe_ci[0] > 0:
        paths.append(("Sharpe", 0, lambda x: x >= 0))
    else:
        reasons.append(f"Sharpe path: ΔSharpe CI lower bound {port.sharpe_ci[0]:+.3f} ≤ 0")
    if port.maxdd_ci[0] > 0 and port.d_sharpe >= 0:
        paths.append(("drawdown", 1, lambda x: x > 0))
    else:
        reasons.append(f"drawdown path: ΔMaxDD CI lower bound {port.maxdd_ci[0]:+.3f} "
                       f"{'≤ 0' if port.maxdd_ci[0] <= 0 else '> 0'} with ΔSharpe {port.d_sharpe:+.3f}")
    for name, k, coin_ok in paths:
        bad_coins = [c for c, d in sorted(coins.items()) if not coin_ok((d.d_sharpe, d.d_maxdd)[k])]
        if bad_coins:
            reasons.append(f"{name} path: fails on {', '.join(bad_coins)} alone")
            continue
        bad_years = [y for y, v in sorted(port.loyo.items()) if not v[k] >= 0]   # NaN counts as a failure
        if bad_years:
            reasons.append(f"{name} path: flips sign without {', '.join(map(str, bad_years))}")
            continue
        return "PASSES", f"qualified on the {name} path; holds for every coin and every leave-one-year-out"
    return "FAILS", "; ".join(reasons)


# ----------------------------------------------------------------------------- run
@dataclass(frozen=True)
class R1Result:
    window: tuple[date, date]
    supplementary_start: date
    costs: tuple
    metrics: Mapping[tuple[str, str, str], Metrics]            # (cost, strategy, series)
    exposure: Mapping[tuple[str, str], tuple[float, float]]    # (strategy, series) → (% days long, switches/yr)
    deltas: Mapping[tuple[str, str, str], DeltaStats]          # (cost, rule, series) vs hold
    verdicts: Mapping[str, tuple[str, str]]                    # rule → (PASSES|FAILS, reason) at DECISION_COST
    yearly: Mapping[tuple[str, str], Mapping[int, float]]      # (strategy, series) → year → return, DECISION_COST
    supplementary: Mapping[tuple[str, str], Metrics]           # (strategy, series), DECISION_COST
    n_boot: int
    seed: int


def _first_defined(pos: np.ndarray) -> int:
    ok = np.flatnonzero(~np.isnan(pos))
    if ok.size == 0:
        raise ValueError("not enough history for the look-back")
    return int(ok[0])


def run(daily_by_symbol: Mapping[str, Sequence[_Day]], costs: Sequence, *, end: date, seed: int = 0,
        n_boot: int = N_BOOT, mean_block: int = MEAN_BLOCK) -> R1Result:
    symbols = sorted(daily_by_symbol)
    days0 = [d.day for d in daily_by_symbol[symbols[0]]]
    for s in symbols[1:]:
        if [d.day for d in daily_by_symbol[s]] != days0:
            raise ValueError(f"{s} days differ from {symbols[0]}; series must cover identical UTC days")
    if any((b - a).days != 1 for a, b in zip(days0, days0[1:])):
        raise ValueError("days are not contiguous")
    o = {s: np.array([d.open for d in daily_by_symbol[s]], dtype=np.float64) for s in symbols}
    c = {s: np.array([d.close for d in daily_by_symbol[s]], dtype=np.float64) for s in symbols}
    pos = {(rule, s): positions(signal(rule, c[s])) for rule in RULES for s in symbols}
    start = max(_first_defined(p) for p in pos.values())
    sup = max(_first_defined(pos[(r, s)]) for r in ("sma200", "sma100", "golden") for s in symbols)
    if end not in days0:
        raise ValueError(f"end {end} is outside the data")
    stop = days0.index(end) + 1
    win = slice(start, stop)
    days = days0[win]
    years = np.array([d.year for d in days])
    strategies = {**{r: {s: pos[(r, s)] for s in symbols} for r in RULES},
                  "hold": {s: np.ones(len(days0)) for s in symbols},
                  "cash": {s: np.zeros(len(days0)) for s in symbols}}

    def series(cost, strat, sl):
        leg = cost.entry_bp
        d = days0[sl]
        per = {s: sleeve_returns(o[s][sl], c[s][sl], strategies[strat][s][sl], leg) for s in symbols}
        per["PORT"] = portfolio_returns(d, [(o[s][sl], c[s][sl], strategies[strat][s][sl]) for s in symbols], leg)
        return per

    idx = stationary_indices(len(days), mean_block=mean_block, n_boot=n_boot, seed=seed)
    mets, deltas, verdicts, yearly = {}, {}, {}, {}
    for cost in costs:
        rets = {strat: series(cost, strat, win) for strat in strategies}
        for strat, per in rets.items():
            for ser, r in per.items():
                mets[(cost.name, strat, ser)] = metrics(r)
                if cost.name == DECISION_COST:
                    yearly[(strat, ser)] = {int(y): float(np.prod(1 + r[years == y]) - 1)
                                            for y in sorted(set(years.tolist()))}
        for rule in RULES:
            for ser in symbols + ["PORT"]:
                a, b = rets[rule][ser], rets["hold"][ser]
                ds, dd = paired_deltas(a, b, idx)
                ma, mb = metrics(a), metrics(b)
                deltas[(cost.name, rule, ser)] = DeltaStats(
                    ma.sharpe - mb.sharpe, mb.max_dd - ma.max_dd, ci(ds), ci(dd),
                    loyo(a, b, years) if ser == "PORT" else {})
        if cost.name == DECISION_COST:
            for rule in RULES:
                verdicts[rule] = verdict(deltas[(cost.name, rule, "PORT")],
                                         {s: deltas[(cost.name, rule, s)] for s in symbols})
    if not verdicts:
        raise ValueError(f"the decision cost case {DECISION_COST!r} is missing")
    exposure = {}
    span_years = len(days) / DAYS_PER_YEAR
    for strat in strategies:
        for s in symbols:
            p = strategies[strat][s][win]
            switches = int(np.sum(p != np.concatenate([[0.0], p[:-1]])))
            exposure[(strat, s)] = (float(p.mean()), switches / span_years)
    dec = next(x for x in costs if x.name == DECISION_COST)
    sup_sl = slice(sup, stop)
    supplementary = {}
    for strat in ("sma200", "sma100", "golden", "hold"):
        for ser, r in series(dec, strat, sup_sl).items():
            supplementary[(strat, ser)] = metrics(r)
    return R1Result((days[0], days[-1]), days0[sup], tuple(costs), mets, exposure, deltas, verdicts, yearly,
                    supplementary, n_boot, seed)


# ----------------------------------------------------------------------------- rendering (T6, deterministic)
def _f(x: float, nd: int = 3) -> str:
    return "nan" if x != x else f"{x:.{nd}f}"


def _pct(x: float) -> str:
    return "nan" if x != x else f"{x * 100:.1f} %"


STRATS = (*RULES, "hold", "cash")
CSV_HEADER = ("cost,strategy,series,cagr,vol,sharpe,sortino,max_dd,calmar,"
              "d_sharpe,d_sharpe_lo,d_sharpe_hi,d_maxdd,d_maxdd_lo,d_maxdd_hi")


def render_csv(res: R1Result) -> str:
    lines = [CSV_HEADER]
    series = sorted({k[2] for k in res.metrics}, key=lambda s: (s == "PORT", s))
    for cost in res.costs:
        for strat in STRATS:
            for ser in series:
                m = res.metrics[(cost.name, strat, ser)]
                d = res.deltas.get((cost.name, strat, ser))
                tail = (["", "", "", "", "", ""] if d is None else
                        [_f(d.d_sharpe, 4), _f(d.sharpe_ci[0], 4), _f(d.sharpe_ci[1], 4), _f(d.d_maxdd, 4),
                         _f(d.maxdd_ci[0], 4), _f(d.maxdd_ci[1], 4)])
                lines.append(",".join([cost.name, strat, ser, _f(m.cagr, 4), _f(m.vol, 4), _f(m.sharpe, 4),
                                       _f(m.sortino, 4), _f(m.max_dd, 4), _f(m.calmar, 4), *tail]))
    return "\n".join(lines) + "\n"


def render_markdown(res: R1Result, meta: Mapping[str, object]) -> str:
    dec = DECISION_COST
    series = sorted({k[2] for k in res.metrics}, key=lambda s: (s == "PORT", s))
    coins = [s for s in series if s != "PORT"]
    out = [
        "# R1 — Long/flat regime timing vs buy-and-hold",
        "",
        "The rules, costs and pass criteria were pre-registered in `specs/10_r1_regime_timing_spec.md` (Gate 1, "
        "2026-12-07) before any result was seen. They were not changed afterwards. Research output: it never "
        "recommends trading.",
        "",
        "## Inputs",
        "",
        f"- Symbols: {meta.get('symbols')}; evaluation window {res.window[0]} → {res.window[1]} "
        f"({meta.get('days')} days on the full data); supplementary SMA window from {res.supplementary_start}.",
        f"- Daily bars aggregated from Binance spot 5 m; irregular outage rows dropped: {meta.get('dropped_rows')}; "
        f"days with fewer than 288 five-minute bars: {meta.get('short_days')}. Exchange-outage days (missing, or fewer "
        f"than 144 five-minute bars) replaced by Binance's official 1 d bar (deviation from spec 11 §1): "
        f"{meta.get('patched', 'none')}.",
        f"- Cross-check against Binance 1 d closes: {meta.get('cross_check')}",
        f"- Paired stationary bootstrap: {res.n_boot} resamples, mean block {MEAN_BLOCK} days, seed {res.seed}; "
        f"intervals are 98.75 % (Bonferroni over {len(RULES)} rules). Input digest `{meta.get('digest')}`.",
        f"- Cost per position change (one leg): "
        + "; ".join(f"`{c.name}` {c.entry_bp:g} bp{' (hypothetical)' if getattr(c, 'hypothetical', False) else ''}"
                    for c in res.costs)
        + f". Hyperliquid legs are hypothetical what-if inputs from {meta.get('fee_source')} plus 1 bp slippage, "
          "not a venue decision. Verdicts use `hl_spot_taker`.",
        "",
        f"## Verdicts (spec 10 §6, at `{dec}`)",
        "",
        "| rule | verdict | reason |",
        "|---|---|---|",
    ]
    for rule in RULES:
        v, why = res.verdicts[rule]
        out.append(f"| {rule} | {v} | {why} |")
    out += ["", f"## Performance at `{dec}`", ""]
    for ser in series:
        out += [f"### {ser}{' (50/50, monthly rebalance)' if ser == 'PORT' else ''}", "",
                "| strategy | CAGR | vol | Sharpe | Sortino | max DD | Calmar | days long | switches/yr |",
                "|---|---|---|---|---|---|---|---|---|"]
        for strat in STRATS:
            m = res.metrics[(dec, strat, ser)]
            if ser == "PORT":
                pin = float(np.mean([res.exposure[(strat, c)][0] for c in coins]))
                sw = float(np.sum([res.exposure[(strat, c)][1] for c in coins]))
            else:
                pin, sw = res.exposure[(strat, ser)]
            out.append(f"| {strat} | {_pct(m.cagr)} | {_pct(m.vol)} | {_f(m.sharpe, 2)} | {_f(m.sortino, 2)} | "
                       f"{_pct(m.max_dd)} | {_f(m.calmar, 2)} | {_pct(pin)} | {sw:.1f} |")
        out.append("")
    out += [f"## Rule minus buy-and-hold at `{dec}` (98.75 % intervals)", "",
            "ΔSharpe = rule − hold; ΔMaxDD = hold − rule (positive means a smaller drawdown).", "",
            "| rule | series | ΔSharpe [CI] | ΔMaxDD [CI] |", "|---|---|---|---|"]
    for rule in RULES:
        for ser in series:
            d = res.deltas[(dec, rule, ser)]
            out.append(f"| {rule} | {ser} | {_f(d.d_sharpe, 2)} [{_f(d.sharpe_ci[0], 2)}, {_f(d.sharpe_ci[1], 2)}] | "
                       f"{_pct(d.d_maxdd)} [{_pct(d.maxdd_ci[0])}, {_pct(d.maxdd_ci[1])}] |")
    years = sorted(next(iter(res.yearly.values())))
    out += ["", "## Calendar-year returns, 50/50 portfolio", "",
            "| year | " + " | ".join(STRATS[:-1]) + " |", "|---|" + "---|" * (len(STRATS) - 1)]
    for y in years:
        out.append(f"| {y} | " + " | ".join(_pct(res.yearly[(s, 'PORT')][y]) for s in STRATS[:-1]) + " |")
    out += ["", "## Leave-one-year-out (portfolio ΔSharpe / ΔMaxDD with that year removed)", "",
            "| year removed | " + " | ".join(RULES) + " |", "|---|" + "---|" * len(RULES)]
    for y in years:
        cells = []
        for rule in RULES:
            v = res.deltas[(dec, rule, "PORT")].loyo.get(y)
            cells.append("" if v is None else f"{_f(v[0], 2)} / {_pct(v[1])}")
        out.append(f"| {y} | " + " | ".join(cells) + " |")
    out += ["", "## Other cost cases (portfolio)", "", "| cost | strategy | CAGR | Sharpe | max DD |", "|---|---|---|---|---|"]
    for cost in res.costs:
        if cost.name == dec:
            continue
        for strat in STRATS:
            m = res.metrics[(cost.name, strat, "PORT")]
            out.append(f"| {cost.name} | {strat} | {_pct(m.cagr)} | {_f(m.sharpe, 2)} | {_pct(m.max_dd)} |")
    out += ["", f"## Supplementary window from {res.supplementary_start} (SMA rules only; not used for verdicts)", "",
            "| strategy | series | CAGR | Sharpe | max DD |", "|---|---|---|---|---|"]
    for (strat, ser), m in sorted(res.supplementary.items(), key=lambda kv: (kv[0][1] == "PORT", kv[0][1], kv[0][0])):
        out.append(f"| {strat} | {ser} | {_pct(m.cagr)} | {_f(m.sharpe, 2)} | {_pct(m.max_dd)} |")
    out += ["", "## Limitations", "",
            "- The 50/100/200-day and 12-month windows are popular because they worked historically on other assets: "
            "the rule choice is not free of data snooping, even though nothing was fitted here.",
            "- About two bear cycles (2018, 2022) are in the sample: thin evidence for regime statistics.",
            "- Survivorship (survivorship bias): BTC and ETH are the survivors of their cohort.",
            "- UK Capital Gains Tax applies to every disposal and penalises switching. It is not modelled. Idle cash "
            "earns 0 %.",
            "- Binance spot prices stand in for the execution venue; Hyperliquid fees are hypothetical inputs.",
            ""]
    return "\n".join(out)
