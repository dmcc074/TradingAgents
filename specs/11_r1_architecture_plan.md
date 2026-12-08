# 11 — R1 Regime Timing: Architecture + Implementation Plan (Phases 2–3 combined)

Status: **APPROVED at Gate 2/3 (2026-12-07).** Spec = `specs/10_r1_regime_timing_spec.md` (approved 2026-12-07). Phases 2 and
3 are combined, as for W0b/W0d. Approval of this document covers both gates. Nothing here may change the
pre-registered rules, costs or pass criteria in spec 10.

## 1. Data path

```
cached 5 m monthly zips (2017-08 → 2026-10, checksum-verified)
  → binance_history.parse_klines_lenient          (outage rows dropped and counted, as W0d)
  → daily_bars.aggregate_daily                     (UTC calendar days)
  → regime_timing.{signals, positions, returns, metrics, bootstrap, verdicts}
  → render_markdown / render_csv → reports/r1_regime_timing_<from>_<to>_<digest8>.{md,csv}
cross-check: Binance spot 1d monthly zips → parse_klines(interval 86400) → compare closes
```

**Daily aggregation (`src/backtest/daily_bars.py`).**
- For each UTC date: open = the first available 5 m bar's open, close = the last available bar's close,
  high/low = max/min, `n_5m` = bars present (288 when complete).
- A day with **no** 5 m bars raises (a whole-day outage is not expected; if one exists it is reported, not
  invented).
- Days with `n_5m < 288` are kept, counted and listed. Their open/close come from the nearest available bar.
- **Cross-check:** daily close vs Binance's own 1d close for every day. The report states the maximum and the 99th
  percentile of the relative difference, plus every day with a difference > 0.10 %. This is reported, never used
  to patch data.

**Return accounting (exact, T+1 open execution).** `pos[t] ∈ {0, 1}` is decided from closes ≤ t−1 and takes
effect at the open of day t. The day-t return of a sleeve is

```
gap_t   = open[t] / close[t−1] − 1          (earned under pos[t−1]; the switch happens at the open)
intra_t = close[t] / open[t] − 1            (earned under pos[t])
cost_t  = leg_bp / 1e4  if pos[t] ≠ pos[t−1]  else 0
r_t     = (1 + pos[t−1]·gap_t) · (1 − cost_t) · (1 + pos[t]·intra_t) − 1
```

- `hold`: pos = 1 from the first evaluated day, paying one entry leg on day one.
- `cash`: r = 0.
- **50/50 portfolio:** two sleeves, rebalanced to equal value at the open of the first day of each month. The
  rebalance cost is the leg cost on the crypto notional actually traded; cash moving between sleeves is free.

## 2. Modules and signatures

```
src/backtest/daily_bars.py
  @dataclass(frozen) DailyBar(day: date, open, high, low, close, n_5m: int)
  aggregate_daily(klines: Sequence[Kline]) -> list[DailyBar]
  cross_check(daily: Sequence[DailyBar], ref: Sequence[Kline]) -> CrossCheck(max_rel, p99_rel, flagged: list[(date, rel)])

src/backtest/regime_timing.py                       # pure numpy; offline only
  RULES = ("sma200", "sma100", "golden", "tsmom")    # fixed by spec 10 §3; no parameters exposed
  signal(rule, close: np.ndarray) -> np.ndarray[float] # 1/0 at day t from closes ≤ t; NaN during warm-up
  positions(sig) -> np.ndarray                        # pos[t] = sig[t−1]
  sleeve_returns(open, close, pos, leg_bp) -> np.ndarray
  portfolio_returns(sleeves: dict[str, (open, close, pos)], days, leg_bp) -> np.ndarray
  metrics(r) -> Metrics(cagr, vol, sharpe, sortino, max_dd, calmar, pct_in, switches_per_yr, cost_drag_bp)
  stationary_indices(n, *, mean_block=30, n_boot=5000, seed) -> np.ndarray[int]     # Politis–Romano
  paired_deltas(r_rule, r_hold, idx) -> (dSharpe[], dMaxDD[])                       # same idx for both
  ci(values, alpha=0.05/4) -> (lo, hi)                                              # 98.75 %
  loyo(r_rule, r_hold, years) -> dict[int, (dSharpe, dMaxDD)]
  verdict(...) -> "PASSES" | "FAILS"                 # exactly spec 10 §6, evaluated at hl_spot_taker
  run(daily_by_symbol, cost_cases, *, window, seed) -> R1Result
  render_markdown(R1Result, meta) / render_csv(R1Result)

src/backtest/regime_cli.py
  python -m src.backtest.regime_cli --from 2017-08 --to 2026-10 [--data DIR] [--reports-dir DIR] [--offline] [--seed 0]
```

**Evaluation windows (spec 10 §3).**
- Main: 2018-08-17 → 2026-10-31, all rules plus hold, identical days.
- Supplementary: the SMA rules from their first full look-back (~2018-03-05). Labelled supplementary; not used
  for verdicts.

**Cost cases.** `hl_spot_maker_in` 6.5 bp/leg and `hl_spot_taker` 8 bp/leg as `CostCase(hypothetical=True)`,
built in the CLI with the source URL and retrieval date printed in the report. `uk_spot_market` and
`uk_spot_limit` come from `config/cost_profiles.toml` (entry leg used for both directions, as a reference). The
verdict uses `hl_spot_taker` only.

**Determinism.**
- One bootstrap index matrix per (series length, seed) is shared by all rules, which makes the comparison paired.
- Fixed formats; a digest of the inputs plus `CODE_VERSION`; create-only report writing, as in W0.

**Boundaries.** Nothing in `src/trader`, `src/risk`, `src/execution`, `src/reflex`, `src/state`, `src/recorder` or
`src/marketdata` imports these modules (import-boundary test extended).

## 3. Tasks (test-first; branch `r1/regime-timing`, built in a separate worktree)

| Task | Tests first | Then |
|---|---|---|
| T1 | `aggregate_daily`: synthetic 2 days of 5 m → exact OHLC and `n_5m`; a day with missing interior bars kept and counted; an empty day raises. `cross_check`: an identical reference → 0; one perturbed day flagged | `daily_bars.py` |
| T2 | Rules on hand-built close series: SMA crossing day, golden cross day, 365-day momentum sign; NaN during warm-up; **no lookahead**: changing close[t] never changes `signal[<t]`, and `pos[t]` never depends on close[t] | `signal`, `positions` |
| T3 | Return accounting: hand-worked 5-day toy with one entry and one exit → exact r_t, including the gap at the switch open and the leg cost; `hold` pays one leg; `cash` is 0; portfolio rebalance cost on crypto notional only | `sleeve_returns`, `portfolio_returns` |
| T4 | Metrics on known series (constant return → known CAGR, vol 0 handled; a known drawdown path → exact MaxDD); stationary bootstrap reproducible by seed, mean block length ≈ 30; rule ≡ hold → every Δ exactly 0; LOYO removes exactly one year | `metrics`, bootstrap, `loyo` |
| T5 | Verdict table: each §6 clause tested in isolation (Sharpe path, MaxDD path with ΔSharpe ≥ 0, a coin failing, a LOYO year flipping sign); only `hl_spot_taker` decides; never prints GO | `verdict`, `run` |
| T6 | Report deterministic; contains the pre-registration statement, the limitations (snooping, ~2 bear cycles, survivorship, CGT not modelled), the cross-check summary and the supplementary-window label | renderers |
| T7 | CLI `--offline` on synthetic cached 5 m + 1d zips: writes the report, `config/` byte-identical, create-only re-run, missing month → exit 2; import boundaries | `regime_cli.py` |
| T8 | Full suite | Real run 2017-08 → 2026-10 (fetch 1d zips for the cross-check: ~111 small files) |

## 4. Deliverable at Gate 4 (R1)

Per rule: PASSES/FAILS with the clause that decided it; metrics vs hold per coin and for the portfolio, at all four
cost cases; per-year table; the cross-check summary. If a rule passes, I list the architectural consequences for
you (daily clock vs locked L3, the role of the Reflex, how calibration works with ~2 independent decisions per
week). If none passes, I record the stop conclusion from spec 10 §6.
