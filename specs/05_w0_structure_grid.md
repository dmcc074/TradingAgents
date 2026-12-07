# 05 — W0 Cost-Feasible Trade Structure: Architecture (Phase 2)

Status: **PROPOSAL, Gate 2 for W0.** Spec = `specs/04_improvement_plan.md` §1 W0 (approved 2026-12-06).
Scope: offline research tool only. It never runs in the trader, changes no config, and calls no model.

## 0. Question it answers

For each candidate bracket (stop, TP/stop ratio, horizon, entry/exit liquidity, cost profile): what is the
win rate of a **signal-free** entry, what payoff does a win/loss carry **after costs**, and therefore **how many
percentage points of win rate a signal would have to add** to be worth trading? Structures needing an implausible
lift are discarded before any signal work.

## 1. Verified inputs (Phase 1 tool check, 2026-12-06)

- `https://data.binance.vision/data/spot/monthly/klines/<SYM>/5m/<SYM>-5m-YYYY-MM.zip` + `.CHECKSUM` exist;
  SHA-256 verified on `BTCUSDT-5m-2024-12` (8,928 rows = 31×288) and `BTCUSDT-5m-2025-11` (8,640 rows = 30×288).
- CSV, **no header**, 12 columns: open_time, open, high, low, close, volume, close_time, quote_volume,
  trade_count, taker_buy_base, taker_buy_quote, ignore.
- **Timestamp unit changed:** milliseconds through 2024 (`1733011200000`), **microseconds from 2025**
  (`1761955200000000`). The parser must normalise by magnitude and a test must pin both.
- ~470 KB per symbol-month → 36 months × 2 symbols ≈ 34 MB.
- Assumption **[STATED, not verified]**: Binance spot BTCUSDT/ETHUSDT 5 m highs/lows are an adequate proxy for a UK
  spot venue's path at 1 %-scale barriers. The basis between major venues is small next to the barriers tested.
  The report prints this caveat.

## 2. Modules

```
src/marketdata/binance_history.py   (extend)
  monthly_url(market, symbol, interval, year, month) -> str
  download_monthly(market, symbol, interval, year, month, dest) -> Path      # checksum-verified, skip if cached+valid
  @dataclass(frozen) Kline(open_ts, close_ts, open, high, low, close, volume, taker_buy_volume, trade_count)
  parse_klines(path: Path, interval_s: int) -> list[Kline]                    # ms/µs normalised, UTC, sorted
      raises DataIntegrityError on: non-monotonic open_time, interval ≠ interval_s, high < max(open,close), etc.
      Pure stdlib. The recorder boundary test (tests/unit/test_import_boundaries.py) bans src.state and numpy
      from src/marketdata/, so this returns Kline, not Bar. The backtest side converts:

src/backtest/kline_bars.py          (new)
  to_bars(klines, symbol, interval_s) -> list[Bar]   # big_prints = 0; last_event_ts = last_recv_ts = close_ts

src/backtest/structure_grid.py      (new; offline only)
  @dataclass(frozen) Cell(side, stop_bp, tp_ratio, horizon_bars, cost: CostCase)
  @dataclass(frozen) CostCase(name, entry_bp, tp_exit_bp, stop_exit_bp, time_exit_bp)   # fee + slippage per leg
  cost_cases(profiles) -> list[CostCase]
  first_passage(bars_arrays, entry_idx, cell) -> (exit_reason[], exit_px[], bars_used[])   # numpy, vectorised
  evaluate_cell(...) -> CellResult
  run_grid(bars_by_symbol, cells, *, stride, min_independent) -> GridResult
  render_markdown(GridResult) -> str ; render_csv(GridResult) -> str

src/backtest/structure_cli.py       (new)
  python -m src.backtest.structure_cli --symbols BTC ETH --from 2023-12 --to 2026-11
         [--data $TA_DATA_DIR] [--stride 6] [--offline]
  downloads to <DATA>/history/binance/spot/klines/<SYM>/5m/ (never inside the repo or OneDrive),
  writes reports/w0_structure_grid_<from>_<to>_<digest8>.md + .csv via review.candidates.write_report
  (guarded, create-only). digest8 = sha256 of (input file checksums, grid, cost cases, stride, code version).
  If the file already exists, the CLI re-renders, compares, and exits 0 if byte-identical, else exits 1.
  It never overwrites.
```

`label_bracket` (`src/backtest/bracket_labeler.py`) stays **unchanged** and is the reference implementation.
The vectorised `first_passage` is a speed path that a test proves equivalent to it (§5).

## 3. Method

**Entry (no own-close leak).** Decision at the close of bar *T*. Entry at the **open of bar T+1**. Barriers are
scanned from bar T+1 onward (same as `label_bracket(future_bars=bars[T+1:])`). If stop and TP are both inside one
bar, the outcome is a **loss** (the existing conservative rule).

**Grid [DEFAULT].**
- `stop_bp ∈ {50, 75, 100, 150, 200, 300, 400}`
- `tp_ratio ∈ {1.5, 2, 3}`
- `horizon ∈ {12, 48, 144, 288}` bars (1 h, 4 h, 12 h, 24 h)
- `side ∈ {long, short}`. Short is reported for drift control only and is marked *not executable under L1*.

That gives 168 cells per cost case.

**Cost cases.** Derived from `config/cost_profiles.toml`; no new fee numbers are introduced.

| Case | Entry | TP exit | Stop / time exit |
|---|---|---|---|
| `uk_spot_market` | taker | taker | taker |
| `uk_spot_limit` (as profiled) | maker | taker | taker |
| `uk_spot_limit+maker_tp` *(sensitivity)* | maker | **maker** | taker |
| `perps` *(reference)* | taker | taker | taker (+ funding: not modelled, as in the profile with `funding_8h_bp=0`) |

Every leg adds `slippage_bp`. The `maker_tp` row is labelled SENSITIVITY: a resting TP limit is maker in reality,
but `CostScenario.exit_liquidity` is locked to taker, and this study does not change that schema.
Maker entries assume a 100 % fill rate, which **flatters** them. The report says so.

**Per-path net return.** For each outcome, the net return = gross barrier/close return − entry cost − the cost
of the exit leg actually taken. R unit = `stop + entry_cost + stop_exit_cost`, so a stop-out is exactly −1 R.

**Metrics per cell.**
- `n` (all strided entries) and `n_ind`: non-overlapping entries, spaced ≥ `horizon` bars apart, which is what
  CIs use.
- Exit mix: % TP, % stop, % time.
- `win_rate` = share with net R > 0, with a Wilson 95 % CI on `n_ind`.
- `b` = mean(R | win) / |mean(R | loss)|; `p_be = 1 / (1 + b)`.
- `EV_random` = mean net R, with a block-bootstrap 95 % CI.
- **`lift_needed = p_be + 0.03 − win_rate`** (percentage points a signal must add; 0.03 = the §2.4 edge buffer).
- Stability: `win_rate` and `EV_random` per half-year and per symbol.

**Drift control.** A rising market inflates long win rates. The report pairs every long cell with its short
mirror and flags cells where `long − short` win rate > 5 pts as **drift-dominated**: their apparent feasibility
is the sample's trend, not a structure property.

**Verdict per cell (never "GO").**
- `CANDIDATE`: `lift_needed ≤ 0.05` [DEFAULT], `n_ind ≥ 200`, and the sign of `lift_needed` is stable across
  half-years.
- `INFEASIBLE`: `b ≤ 0` (a TP hit still loses money) or `lift_needed > 0.10`.
- `MARGINAL` otherwise.

**Gaps.** Missing 5 m intervals (exchange outages) are detected from `open_time` steps. Entries whose
`[T+1, T+horizon]` window touches a gap are dropped and counted in the report.

**Performance.** `stride = 6` (an entry every 30 min) gives ~52 k entries per symbol over 36 months. The
vectorised loop is O(horizon) numpy operations over the entry vector per cell. The expected runtime is minutes on
the dev PC. `stride = 1` stays available for a final check of the chosen cell.

## 4. Consequences flagged now (they shape the operator's pick, not this tool)

1. `StrategyConfig.decision_interval_s` is **locked at 300** (L3). A 4–24 h horizon works with a 5 m clock, but
   then up to 288 overlapping decisions share one outcome window. A 1 h clock would be an L3 change through the
   gates.
2. `stop_max_bp = 250` clips the ATR stop today. Any chosen stop above 250 bp needs a `StrategyConfig` candidate.
3. **Calibration data slows down.** Independent outcomes are one per symbol per horizon. At 24 h, two symbols give
   ~2 per day, so the LIVE cold-start floor (`n ≥ 300`) takes ~5 months of paper. At 4 h it takes ~25 days. This
   trade-off should weigh in the pick.
4. The grid uses fixed-bp stops. Production uses an ATR multiple. If a fixed-bp cell wins, a follow-up run checks
   the matching ATR multiple before any config candidate.

## 5. Test plan (Phase 4 writes these first)

| Test | Asserts |
|---|---|
| `test_parse_klines_ms_and_us` | Tiny in-memory zips in both units → identical UTC datetimes. Wrong interval, non-monotonic or bad-OHLC rows raise. |
| `test_download_checksum` | Monkeypatched HTTP: a mismatch raises `DataIntegrityError` and writes no file; a valid cached file is not re-downloaded. No network in CI. |
| `test_fast_path_equals_reference` | On seeded random-walk bars (with planted same-bar double hits and gaps), `first_passage` matches `label_bracket` exit reason, price and bars used for every entry and every cell shape. |
| `test_entry_is_next_open` | Changing bar T's close leaves every outcome unchanged; changing bar T+1's open changes the entry price. |
| `test_hand_worked_cell` | Pins `b`, `p_be` and `lift_needed` for a hand-computed toy series. |
| `test_report_deterministic` | Same inputs → byte-identical markdown and CSV. |
| `test_import_boundaries` (extend) | `src.backtest.structure_grid` / `structure_cli` are not imported by `src.trader`, `src.recorder` or `src.risk`. |
| `test_report_guard` | The CLI writes only under `reports/`; `config/` is byte-identical after a run. |

## 6. Out of scope

Signals, Jev calls, config edits, `CostScenario` schema changes, ATR-mode stops (follow-up), and order-book
or funding data.
