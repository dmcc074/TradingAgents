# 06 — W0 Implementation Plan (Phase 3)

Status: **PROPOSAL, Gate 3 for W0.** Architecture = `specs/05_w0_structure_grid.md` (approved 2026-12-07).
Discipline: each task is test-first. Write the tests and see them fail RED via `tests.conftest.impl`, then
implement until green, then run the full suite. Branch: `w0/structure-grid` off `main`. One commit per task.
Run commands with `uv run --system-certs`.

## Task order

### T1 — Kline download + parser (`src/marketdata/binance_history.py`)
- Tests first: `tests/unit/marketdata/test_binance_klines.py`
  - `test_parse_klines_ms_and_us`: two in-memory zips (2024 ms row, 2025 µs row) give the same `datetime` UTC.
  - `test_parse_rejects_bad_rows`: non-monotonic open time, wrong interval, `high < max(open, close)`,
    `low > min(open, close)`, wrong column count, non-finite values → `DataIntegrityError`.
  - `test_parse_reports_gaps`: a missing 5 m interval is allowed in the parse, and `find_gaps()` returns it.
  - `test_monthly_url`: exact URL for `BTCUSDT 5m 2024-12`.
  - `test_download_monthly_checksum`: monkeypatched `httpx.Client`; a mismatch raises and leaves no file; a cached
    file whose checksum sidecar matches is not re-fetched.
- Implement `monthly_url`, `download_monthly` (writes `<name>.zip` + `<name>.zip.CHECKSUM` atomically),
  `Kline`, `parse_klines`, `find_gaps`. Stdlib only (`zipfile`, `csv`, `datetime`).
- Unit rule: `ts ≥ 1e14` → µs, `ts ≥ 1e11` → ms, else → `DataIntegrityError`.
- Must keep `test_recorder_static_imports_stay_inside_the_allowed_surface` green.

### T2 — Kline → Bar adapter (`src/backtest/kline_bars.py`)
- Test: `tests/unit/backtest/test_kline_bars.py`: field mapping, `interval_s` carried, `big_prints == 0`, and
  `last_event_ts == close_ts`.
- Implement `to_bars`.

### T3 — Cost cases (`src/backtest/structure_grid.py`, part 1)
- Test: `test_cost_cases_from_profiles`: built from the real `config/cost_profiles.toml` via
  `load_cost_profiles`. Pins the four cases' per-leg bp (fee + slippage) and asserts no fee number appears in the
  module source. The sensitivity case is marked `sensitivity=True`.
- Implement `CostCase`, `cost_cases()`.

### T4 — Vectorised first passage (part 2): the correctness core
- Tests: `tests/unit/backtest/test_structure_grid.py`
  - `test_fast_path_equals_reference`: seeded random-walk bars (≥ 5,000), with planted same-bar double hits,
    exact-touch prices and a gap. For every cell shape in a reduced grid (stops 50/200, ratios 1.5/3,
    horizons 12/48, both sides) and every entry, the exit reason, exit price and bars used equal
    `label_bracket(side, entry_px=bars[T+1].open, …, future_bars=bars[T+1:], cost_frac=0)`.
  - `test_entry_is_next_open`: perturbing bar T's close changes nothing; perturbing bar T+1's open changes the
    entry price.
  - `test_gap_windows_dropped`: entries whose window touches a gap are excluded and counted.
- Implement `first_passage()` with numpy: loop k = 1..H over the entry vector; stop is checked before TP each
  step (same-bar → loss); the first hit is latched.
- Float rule: compare with the same `<=` / `>=` as `label_bracket`. Barrier prices are computed by the same
  formula, so exact-touch cases agree.

### T5 — Cell metrics + verdict (part 3)
- Tests:
  - `test_hand_worked_cell`: a 10-entry toy series with known outcomes → pins `win_rate`, `b`, `p_be`,
    `lift_needed`, `EV_random`.
  - `test_net_r_per_path`: a stop-out is exactly −1 R under every cost case; a TP R = (tp − entry − tp_exit) / unit.
  - `test_independent_sampling`: the `n_ind` entries are ≥ horizon bars apart and deterministic.
  - `test_wilson_and_bootstrap_seeded`: CIs are reproducible with a fixed seed and contain the point estimate.
  - `test_verdicts`: `b ≤ 0` → INFEASIBLE; lift 0.04 with stable halves and `n_ind` 250 → CANDIDATE; an unstable
    sign → MARGINAL; nothing ever renders "GO".
  - `test_drift_flag`: long − short win rate > 5 pts → `drift_dominated`.
- Implement `evaluate_cell`, `run_grid`, half-year and per-symbol splits.

### T6 — Rendering (part 4)
- Tests: `test_report_deterministic` (byte-identical md + csv over two runs); `test_report_has_caveats`
  (proxy-venue, maker-fill-100 % and drift caveats present; short rows labelled not executable under L1).
- Implement `render_markdown`, `render_csv`. Sort order: cost case, side, verdict, `lift_needed`.
  Floats are printed with fixed formats.

### T7 — CLI (`src/backtest/structure_cli.py`)
- Tests: `tests/unit/backtest/test_structure_cli.py`
  - `--offline` with a cache of synthetic monthly zips written by the test → a report appears under a temp
    `reports/`, and `config/` is byte-identical (reuses the `_tree_digest` pattern from `test_edge_cli.py`).
  - A re-run with identical inputs → exit 0, no new file. Different content under the same name → exit 1.
  - `--offline` with a month missing → exit 2 with the list of missing months. No network.
  - The data directory is resolved via `Settings.data_dir` (project-root anchored) and refuses a path inside the
    repo.
- Implement argument parsing, download loop (sequential, polite, resumable), digest, and writing.

### T8 — Boundaries + docs
- Extend `tests/unit/test_import_boundaries.py`: no module under `src/trader`, `src/risk`, `src/execution`,
  `src/reflex` or `src/state` imports `src.backtest.structure_grid`, `structure_cli` or `kline_bars`
  (static AST check, same helper).
- README: a short "W0 structure grid" section with the command.
- `specs/03_test_plan.md`: append the W0 test list with a pointer to this file.

### T9 — Full suite + real run
- `uv run --system-certs pytest tests -q`. Must be all green, with only the live Jev tests skipped.
- Real run (network, public data, no secrets):
  `uv run --system-certs python -m src.backtest.structure_cli --symbols BTC ETH --from 2023-12 --to 2026-11`
  This downloads ~34 MB into `TA_DATA_DIR/history/`. Record the runtime and gap counts.
- Then run `stride = 1` on the top CANDIDATE cells only, to confirm.

## Deliverable at Gate 4 (W0)
Green suite output, the generated `reports/w0_structure_grid_*.md`, a short summary of the CANDIDATE cells (or a
plain "none survive" if that is the result), and the consequences from 05 §4 applied to them. You then pick a
structure, which becomes a `config/strategy.toml` **candidate**. Nothing in `config/` changes in W0.

## Risks to watch while building
- Exact-touch floating-point differences between the numpy path and `label_bracket` (T4 is designed to catch
  them).
- Binance outage gaps around known incidents. They are counted, not interpolated.
- The report could tempt someone to pick the best-looking of 672 cells. The report states the number of cells
  tested, and CANDIDATE requires half-year stability, not just a good average.

Estimated size: ~600 lines of code + ~500 lines of tests.
