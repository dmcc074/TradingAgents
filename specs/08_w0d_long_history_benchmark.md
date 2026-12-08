# 08 — W0d Long History + Buy-and-Hold Benchmark: Architecture + Implementation Plan (Phases 2–3 combined)

Status: **PROPOSAL, Gate 2/3 for W0d.** The operator approved W0d on 2026-12-07. Phases 2 and 3 are combined, as for
W0b (`specs/07`), because the change is small. Approval of this document covers both gates.

## 0. Question

W0c found that on Hyperliquid-spot-level costs (13–16 bp round trip), the best long shape (1,000 bp stop, 3:1, 7-day
hold) needs ~0 pts of lift. But 82 % of its exits are the time stop, so it is mostly "being long". Two things are
still unknown:

1. Does that hold over **full bull and bear cycles** (2018 and 2022 bear markets), with ~3× the independent
   outcomes?
2. Does any bracket shape **beat simply holding** for the same horizon from the same entries? For a long/flat
   strategy, that is the real bar. Beating zero is not.

## 1. Design

**Data.** Binance spot 5 m, BTCUSDT + ETHUSDT, **2018-01 to 2026-10** (106 months; the existing CLI and cache).
Exchange outage gaps in 2018–2020 are counted and their windows dropped, as now.

**Benchmark: buy-and-hold over the same horizon (`hold_H`).** For every evaluated entry `e` and horizon `H`:
- `hold_ret = close[e+H-1] / open[e] − 1` (long only) minus the cost case's entry and time-exit legs. That is the
  same entry price, window and costs as the bracket, with no stop and no TP.
- Computed once per (symbol, horizon, cost) over the same valid entries the bracket rows use, so the comparison is
  paired.

**New per-row metrics (long rows):**
- `ev_bp`: the bracket's mean net return per trade in bp. Today EV is only in R, which can't be compared across
  stop sizes.
- `hold_ev_bp`: the benchmark's mean net return in bp, same entries.
- `excess_bp = ev_bp − hold_ev_bp`, with a **paired** bootstrap 95 % CI on the independent entries (the
  per-entry difference, resampled).
- `beats_hold`: the excess CI lower bound > 0.

**Report additions.**
- A section "Bracket vs buy-and-hold (long, pooled)": per cost case, the best long cell by `excess_bp`, with its
  CI and `beats_hold`.
- A line per cost case: the count of long cells whose excess CI is entirely above 0 / entirely below 0.
- A caveat: buy-and-hold over a bull-heavy sample is a high bar for a long/flat strategy. The answer can
  legitimately be "brackets mostly cut exposure; they don't add return".

**Verdict rule unchanged.** `beats_hold` is reported alongside the verdict, not folded into it, so W0–W0c
results stay comparable. CSV gains `ev_bp, hold_ev_bp, excess_bp, excess_lo, excess_hi, beats_hold` (empty on
short rows). `CODE_VERSION` → `w0-structure-grid/4`.

## 2. Tasks (test-first, branch `w0d/long-history`, built in a separate worktree; your checkout is not touched)

| Task | Tests first | Then |
|---|---|---|
| T1 | `hold_returns()`: hand-built bars → exact net bp for a 3-bar hold; entries/window identical to the bracket's valid set; equals the bracket's time-exit return when no barrier is touched | `structure_grid.hold_returns()` |
| T2 | Paired excess: a toy where the bracket equals hold → excess 0 and CI contains 0; a bracket that stops out a crash → positive excess; seeded CI deterministic; short rows have empty fields | `summarize()` gains the bp and excess fields |
| T3 | Report: the benchmark section, counts and caveat present; CSV columns; deterministic | renderers, `CODE_VERSION` bump |
| T4 | full suite | Real run: `--from 2018-01 --to 2026-10 --stops 300,500,750,1000 --ratios 1.5,2,3 --horizons 288,864,2016 --hypothetical-rt-bp 13,16` (offline after the pre-fetch) |

## 3. Deliverable at Gate 4 (W0d)

For Hyperliquid-spot-equivalent costs and the profiled UK spot costs:
- Is any long bracket shape stable across 2018–2026 half-years?
- Does any shape beat buy-and-hold with a CI above zero?

Then a recommendation: a low-frequency long/flat re-scope, or stop.
