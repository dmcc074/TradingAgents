# 10 — R1 Long/Flat Regime Timing: Specification (Phase 1)

Status: **APPROVED at Gate 1 (2026-12-07): rules, pass criteria and 2017 data fetch.** The operator chose Option B on 2026-12-07 after W0d. This document
fixes the research question, the rules and the pass criteria **before any result is seen** (pre-registration). Once
approved, these may not be changed after the run without a new gate and a note in the report.

## 0. Why this question

W0–W0d (`specs/04`–`08`, reports dated 2026-12-07) established, on BTC/ETH 2018-01 to 2026-10:
- No bracket structure adds return over simply holding for the same window, at any cost level tested (0 of 36
  long setups have an excess-return CI above zero).
- Results split by market regime. Bull half-years need negative lift; bear half-years (2018, 2021 H1, 2022 H1)
  need +6 to +14 pts.
- At Kraken Tier 1 UK spot costs, even holding loses at weekly turnover. Hyperliquid-spot-level costs
  (13–16 bp round trip) are workable.

So the only plausible source of value for a long/flat strategy is **timing**: being out of the market in
sustained down-trends. Simple trend filters are the cheapest, most-studied version. **If a pre-registered simple
filter cannot beat buy-and-hold on risk-adjusted terms, more complex signals (Jev, fitted models) are not worth
building on this asset pair.**

## 1. Research question (pre-registered)

> On BTC and ETH spot, daily decisions, long or flat only, after Hyperliquid-spot-level costs: does any of four
> fixed trend filters deliver a **higher Sharpe ratio** or a **smaller maximum drawdown** than buy-and-hold,
> with statistical confidence, consistently across both coins and not because of one year?

## 2. Verified inputs (Phase 1 tool check, 2026-12-07)

- Binance spot 5 m monthly klines exist from **2017-08** for both BTCUSDT and ETHUSDT (2017-07 returns 404).
  2018-01 to 2026-10 is already cached and checksum-verified in `C:\ta-data\data\history` (92 MB). 2017-08 to
  2017-12 is to be fetched (5 months × 2 symbols).
- Binance spot **1d** monthly klines exist (BTCUSDT-1d-2022-06 checked). They are used only to cross-check the daily
  bars aggregated from 5 m. The study runs on 5 m-derived bars, so gaps and outage drops are handled one way
  throughout.
- The kline parser, lenient outage handling, cost profiles and guarded report writer are reused from W0
  (`src/marketdata/binance_history.py`, `src/review/candidates.py`). numpy is already a dependency.
  No new packages.

## 3. Rules (fixed now; no parameter is fitted)

Signal at the **UTC daily close of day D** using closes up to and including D. The position takes effect at the
**open of day D+1** (no own-close leak), held until the next change. The windows are the conventional literature
values, not chosen on this data.

| Id | Long when | Else |
|---|---|---|
| `sma200` | close > SMA(close, 200) | flat |
| `sma100` | close > SMA(close, 100) | flat |
| `golden` | SMA(50) > SMA(200) | flat |
| `tsmom` | close / close 365 days earlier − 1 > 0 (12-month time-series momentum) | flat |

**Benchmarks:** `hold` (always long from the first evaluated day) and `cash` (always flat, 0 % return).

**Evaluation window:** the first day on which **every** rule has its full look-back, through 2026-10-31. That is
2018-08-17 for `tsmom` (365 d from 2017-08-17), so all rules and `hold` are scored on the identical window
2018-08-17 → 2026-10-31. A second report section scores the three SMA rules from ~2018-03 (200 d warm-up) to show
the early-2018 bear market, labelled supplementary.

**Each coin is traded independently** with 100 % of its own sleeve. Results are reported per coin and for a
50/50 portfolio rebalanced monthly. There is no leverage and no shorting (L1).

## 4. Costs

- Every position change (flat → long or long → flat) pays **one leg**:
  - `hl_spot_maker_in`: 6.5 bp/leg (13 bp round trip);
  - `hl_spot_taker`: 8 bp/leg (16 bp round trip).
  These are Hyperliquid base-tier spot fees (maker 4.0 bp, taker 7.0 bp), fetched 2026-12-07 from
  `https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees`, plus the existing 1 bp slippage assumption. Here
  they are **hypothetical what-if inputs** (CostCase `hypothetical=True`), not a config profile, until the operator
  decides on a venue.
- The `uk_spot_market` and `uk_spot_limit` profiles from `config/cost_profiles.toml` are reported for reference.
- `hold` pays one entry leg on day one. `cash` pays nothing. Idle cash earns 0 % (no yield assumed).

## 5. Metrics

Per rule, per coin, per cost case, all from daily returns (365 days/year; crypto trades every day):
- CAGR, annualised volatility, **Sharpe** (risk-free 0), Sortino, **maximum drawdown**, Calmar, % of days in the
  market, number of switches per year, and annual cost drag in bp.
- Differences vs `hold` on the same days: ΔSharpe and ΔMaxDD (rule − hold; a positive ΔMaxDD means a smaller
  drawdown).
- **Stationary block bootstrap** (Politis–Romano, mean block length 30 days, 5,000 resamples, fixed seed) of the
  paired daily return series. It gives **98.75 % CIs** for ΔSharpe and ΔMaxDD: a Bonferroni correction for the 4
  rules (α = 0.05 / 4).
- Per calendar year: rule return vs hold return. A leave-one-year-out ΔSharpe for each held-out year.

## 6. Pass criteria (pre-registered)

A rule **PASSES** only if **all** of these hold at the `hl_spot_taker` (16 bp) cost case:
1. Either the **ΔSharpe** 98.75 % CI lower bound is > 0 on the 50/50 portfolio, **or** the **ΔMaxDD** 98.75 % CI
   lower bound is > 0 **and** the ΔSharpe point estimate is ≥ 0.
2. The same-sign improvement (ΔSharpe ≥ 0 or ΔMaxDD > 0, whichever qualified it in item 1) holds for **BTC alone
   and ETH alone**.
3. Leave-one-year-out: the qualifying Δ point estimate stays ≥ 0 when **any single year** is removed.

Otherwise a rule is **FAILS**. If no rule passes, the recorded conclusion is: *no simple timing edge over
buy-and-hold at retail costs; do not build signal infrastructure for long/flat BTC/ETH*. The report never says GO.

Stated limitations (in the report):
- The literature windows were popularised because they worked historically elsewhere, so the selection is not
  free of snooping.
- 8 years is about 2 bear cycles, which is thin for regime statistics.
- Survivorship: BTC and ETH are the survivors of their cohort.
- Results are gross of tax. UK CGT on every disposal (spec 01 §9 item 21) penalises switching and is not
  modelled.

## 7. Scope

Offline research only. Planned home: `src/backtest/regime_timing.py` + `regime_cli.py`, writing to `reports/`
through the guarded writer. **Out of scope:** Jev, the trader, `config/`, sizing, venue adapters, any live path,
and fitted or tuned parameters. Architectural consequences of a PASS (daily clock vs locked L3, the role of the
Reflex, calibration cadence) are listed for the operator at Gate 4 and are not designed here.

## 8. Gate 1 exit checklist (needs you)

- [x] Approve the 4 rules and windows **as fixed** (no additions after results).
- [x] Approve the pass criteria (§6), including Bonferroni and the 16 bp decision cost case.
- [x] Approve fetching 2017-08 to 2017-12 (public data, ~5 MB).
- [x] Separately: still open from W0d, merge `w0d/long-history` into `main`?

## Result (Gate 4 approved 2026-12-07)

Report `reports/r1_regime_timing_2017-08_2026-10_9bc1a8bc.md` (input digest `9bc1a8bc0eb645e6`, local, gitignored).
**All four rules FAIL §6** at `hl_spot_taker`. The 50/50 portfolio's ΔSharpe and ΔMaxDD 98.75 % intervals include 0
for every rule. Best rule sma100: Sharpe 1.05 against 0.79 for hold, max DD 55 % against 76 %, ΔSharpe +0.26
[−0.33, +0.89], ΔMaxDD +22 pts [−4, +49]. Stop conclusion applies: no simple timing edge was demonstrated, so no
signal infrastructure is built for it. Any re-test needs a new pre-registered spec. One deviation: the Binance
2018-02-08/09 outage days were filled from the official 1 d bars (spec 11 §1 had said to raise), and the report
lists them.
