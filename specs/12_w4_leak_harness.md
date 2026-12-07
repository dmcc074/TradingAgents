# W4 — Leak Checklist Harness: Specification (Phase 1)

Status: **APPROVED at Gate 1 (2026-12-07)**. Open operator decisions (§ "Open") take the proposed defaults until the operator overrides them.
Parent: `specs/04_improvement_plan.md` §1 W4 and §4 step 2. Rules: `CLAUDE.md`, `specs/01_system_spec.md` §4.3 and §6.1.

## 0. Why W4, given W0–W0d and R1

The offline studies W0–W0d (specs 05–08) found no bracket structure that beats buy-and-hold at retail costs. A
long/flat daily regime-timing study (R1, specs 10–11) is now running. So W4 is **not** justified by "W1/W2 need
it next". It is justified because the paper trader (`src/trader/main.py`) and the nightly loop
(`src/review/nightly_postmortem.py`) exist and run. Any leak in them corrupts every later evaluation, whatever it is.

| Part | Matters if R1 fails | Matters if R1 passes |
|---|---|---|
| §1 Paper fill latency | Yes. The paper/replay engine is the only execution simulator. | Yes. R1 paper-trading would run through it. |
| §2 Sealed test window | Yes. The nightly loop keeps proposing gates and calibration maps. | Yes. |
| §3 Trial counter + haircut | Yes. It is the overfitting guard for any future study. | Yes. It also applies to R1's own variants if they are re-run. |
| §4 Harness checks | Yes. They are generic over arms and studies. | Yes. R1 would be its first non-Jev customer. |

## 1. Paper fill latency (checklist item 2: "entry at the signal candle's own close")

**Current state.** `src/execution/paper.py` docstring: market orders "fill IMMEDIATELY at the current causal top
of book". `latency_ms` (default 250) is "recorded for reports" only (`PaperExchange.__init__`). Spec 01 §4.3 rule 7
and §6.1 require a fill no earlier than `decision_ts + exec_latency`, against the book at that later time. In replay
the `ReplayClock` only moves on `recv_ts` (`src/marketdata/replay_feed.py`). The cached Reflex adds no time, so
replay entries fill at the decision instant's touch.
**Second, related hole.** Shadow labels set their entry price from the touch at `env.as_of_ts`
(`src/trader/loop.py` `_queue_label`). Those labels feed the nightly Brier, calibration and gate proposals.

**Proposed behaviour (`PaperExchange`):**
1. A `market` submit no longer fills inline. It records `_PendingMarket(cid, payload, submit_ts=clock.now(),
   due_ts=submit_ts + latency_ms)` and returns `OrderAck(cid, "accepted", 0.0, None)`. Idempotency is unchanged.
2. New `PaperExchange._fill_due_markets(snap)`, called at the top of `on_book`. The order fills on the **first book
   update for that symbol whose arrival clock time ≥ `due_ts`**. Arrival means `clock.now()` when `on_book` runs,
   which is `recv_ts` in replay. Buys fill at `asks[0]·(1+s)` and sells at `bids[0]·(1−s)`, so this keeps today's
   touch-plus-slippage model. FillRecord `ts` = that later clock time. Walking L2 depth stays out of scope (§6).
3. **No update in time.** If no qualifying book arrives by `due_ts + max_fill_wait_ms`, the order is cancelled.
   The status is `"cancelled"`, an existing `AckStatus` in `src/execution/protocol.py`, and the journal reason is
   `no_book_after_latency`. Nothing fills. `max_fill_wait_ms` defaults to `max_staleness("book")` (5 s, spec 01
   §4.3 rule 8). Expiry is checked in `on_book` and in a new `PaperExchange.expire_pending(now)`, called from
   `DecisionPipeline.on_clock` (`src/trader/loop.py`).
4. `latency_ms=0` keeps the old behaviour as an explicit test seam. A process-wide default of 0 is refused.
5. Restart: pending market orders are **not** persisted. `export_state` omits them, and on restore they count as
   cancelled. They are at most `latency + max_fill_wait` old.

**Knock-on changes (two-phase entry).** `OrderManager.execute` (`src/execution/order_manager.py`) today treats
`filled_qty <= 0` as "entry not filled". New flow:
- `execute()` → entry ack `"accepted"` → return `ExecutionReport(entry_filled=False, detail="entry pending")` and
  record `_pending_entries[cid] = auth`.
- New `OrderManager.on_entry_filled(fill) -> ExecutionReport`, called from `DecisionPipeline._sync_fills`. It places
  stop, then TP, through the existing `_protect` path. The L7 stop deadline counts from the fill. The pipeline
  registers the `TradeRecord` with `entry_ts = fill.ts` and `entry_px = fill.price`.
- The risk engine counts a pending entry as an open position for concurrency and exposure limits, so a second
  decision cannot double up during the latency window.
- Labels: `_queue_label` stores `entry_px=None, entry_due_ts=decision_ts+latency`. New
  `DecisionPipeline._resolve_label_entries(snap)` sets it from the same first-book-after-latency rule. An unresolved
  label is dropped and counted (`labels_dropped_no_book`).

**Effect on existing tests (expectations change, intent stays):**
- `tests/unit/execution/test_paper_and_costs.py::test_market_entry_fills_at_touch_plus_slippage_and_pays_taker_fee`
  → ack is `"accepted"`. The fill happens at the *later* book's touch after `ReplayClock` advances ≥ 250 ms.
  `test_submit_is_idempotent_on_client_order_id` keeps "exactly one fill" but must push a later book.
- `tests/replay/test_end_to_end_paper.py::test_every_entry_has_stop_and_tp_and_no_lookahead` tightens from
  `decision_as_of_ts <= entry_ts` to `entry_ts >= decision_ts + latency`. Trade counts, PnL and journal digests in
  `tests/replay/*` change. The fixtures are regenerated **once** under an explicit "W4 fill model" commit (CODE_VERSION bump), not tuned.
- `tests/unit/test_restart_persistence.py` gains a "pending market is dropped on restore" case.

## 2. Sealed final test window (checklist item 5: "tuned on the test slice")

**Current state.** `nightly_postmortem.py`: `run_nightly` reads a rolling `lookback_days=30` window through
`_load`. `_split` takes the last `HOLDOUT_FRAC = 0.30` as a chronological holdout. `_threshold_proposal` re-tries
all 8 `GATE_GRID` values every night. So the holdout is not literally the same each night. It slides, and
tonight's holdout becomes later nights' training. Selection is repeated on overlapping data with no fixed slice it
never saw. The existing reason string already says "8 gates were tried … treat as a hypothesis".

**Design (`src/review/seal.py`, new):**
- `SealRecord(seal_id, start_ts, end_ts, created_ts, created_by="operator", note)`. It is stored as
  `data/seal/seal_<seal_id>.json`, written **create-only** with the same exclusive-create technique as
  `src/review/candidates.py::_guarded_write` (a new guarded writer scoped to `data/seal/`). The nightly loop
  never writes here. Only the operator CLI `python -m src.review.seal create --start … --days N` does.
- `load_active_seal(seal_dir) -> SealRecord | None`: the newest seal that has no matching
  `seal_<id>.opened.json`.
- `assert_readable(start, end, seal)` raises `SealViolation` (new, `src/common/errors.py`) if `[start, end)`
  overlaps `[seal.start_ts, seal.end_ts)`. Wired into `nightly_postmortem._load` and any future proposal-generating
  reader. `run_nightly` clamps its window end to `seal.start_ts` before calling `_load`. A direct query past it raises.
- **Opening.** `python -m src.review.seal evaluate --seal <id> --candidate <file>` runs the frozen candidate once
  on the sealed window, after `end_ts`. It writes `seal_<id>.opened.json` create-only with the result and the trial
  count (§3). A second evaluate on the same seal raises. After opening, the window is ordinary history and the
  operator may create the next seal starting at or after `end_ts`.
- Every proposal JSON records `seal_id` and `trainable_end`. If the window is unchanged since the last run, the
  nightly report says "sealed: no new trainable data" and writes no new proposal.
- **Relation to the 30 % holdout.** It stays as the *inner* selection check, computed only on data before
  `seal.start_ts`. The seal is the *outer*, one-shot test. Holdout confirmation is necessary. Seal confirmation is
  what a promotion claim cites.

## 3. Trial counter and multiple-testing haircut

- New `src/review/trials.py`. `TrialLedger(path=data/trials/trials.jsonl)` is append-only, one line per proposal
  run: `{run_ts, seal_id, family, n_tried, configs_digest}`. `family` is `confidence_gate` or `calibration`.
  `cumulative_trials(seal_id, family) -> int` sums over the current seal epoch. The count resets only when a new
  seal (fresh, unseen data) begins.
- `_threshold_proposal` records `n_tried = len(GATE_GRID)`. `_calibration` records the maps it compares (pooled +
  per regime fitted). Both write `n_trials_run` and `n_trials_cumulative` into the proposal JSON and the report.
- **Options.** (a) **Bonferroni on the CI alpha.** Replace the fixed `LCB_Z = 2.0` with
  `z_K = NormalDist().inv_cdf(1 − α/K)`, using stdlib `statistics`, so no new dependency. For bootstrap CIs, call
  `src/review/edge_eval.py::bootstrap_mean_ci(alpha=α/K)`. (b) **Deflated Sharpe ratio** (Bailey & López de Prado).
  This adjusts an observed Sharpe for the number of trials, the variance of Sharpe across trials, skew, kurtosis
  and sample length.
- **Recommendation: (a) Bonferroni gates. (b) DSR is not adopted now.** Reasons:
  - The nightly statistic is a mean-R lower bound on small independent samples (`MIN_THRESHOLD_N = 30`,
    `MIN_HOLDOUT_THRESHOLD_N = 15`). DSR's skew, kurtosis and cross-trial variance estimates are unstable there.
  - Bonferroni needs only K. It is conservative under the strong correlation of nested gates, which is the safe
    direction for a risk-loosening proposal.
  - It plugs into the two places that already compute bounds.
  - DSR becomes reasonable for strategy-level return series (W2, R1 re-runs) and can be added as a reported,
    non-gating column then.
- A tripwire: the report flags when `z_K` exceeds what the available n can ever pass, and says so in plain words.
  No proposal is not a failure.

## 4. Harness: `src/backtest/leak_checks.py` + `tests/leak/`

Each check is a pure function returning `LeakCheckResult(item, status: "pass"|"fail"|"n/a", detail)`.
`run_leak_checks(subject) -> list[LeakCheckResult]` is the entry point a new arm or artifact must pass before
paper. `"n/a"` must name the condition that makes the item required.

| # | Checklist item | Check (function) | Applies to |
|---|---|---|---|
| 1 | Feature uses future data | `check_prefix_invariance(files, cut_ts, reflex)`: a replay truncated at `cut_ts` and a full replay give identical envelopes and decisions for every `as_of_ts ≤ cut_ts`. This adds the replay-level "inject one future tick" test from spec 01 §4.3, which is absent today. Existing `src/state/causal.py::CausalGuard`, `tests/property/test_no_lookahead.py` and `tests/unit/state/test_causal_guard.py` stay. | paper/replay, any arm |
| 2 | Entry at signal candle's own close | `check_fill_after_latency(fills, decisions, latency_ms)`: every entry fill `ts ≥ decision_ts + latency`, and its price comes from a book with arrival ≥ that time. `check_label_entry_after_latency(outcomes)` does the same for shadow labels. `check_bar_entry_next_open(entries, decision_bars)` covers bar studies: entry index > decision bar index. `src/backtest/structure_grid.py` already enters at bar T+1 open; this pins it. | replay, labels, offline grids |
| 3 | Dead / delisted coins left out | `check_universe_point_in_time(symbols)`: **n/a** while `config/trader.toml` `symbols ⊆ {"BTC","ETH"}`. **fail** if any other symbol appears without a point-in-time universe file (`data/universe/<date>.json`, listing and delisting dates). | universe expansion |
| 4 | Scaling fitted on whole history | `check_fit_window(artifact, trainable_end)`: any fitted artifact's `fit_window_end ≤ trainable_end ≤ seal.start_ts`. Today that is `CalibrationArtifact.fit_window_*` in `specs/schemas.py`; W2 adds scaler windows ⊆ training window. Runtime features are already causal rolling (spec 01 §4.3 rule 4). | calibration, future fitted models |
| 5 | Tuned on the test slice | `check_seal_respected(proposals, seal_dir)`: every proposal's `trainable_end ≤ seal.start_ts`, and no `seal_<id>.opened.json` exists more than once per seal. `check_trials_recorded(proposal)`: `n_trials_cumulative ≥ n_trials_run ≥ 1`, and the bound used `z_K` for that K. | nightly loop, any study |

## 5. Acceptance criteria and tests

| Item | Acceptance | Tests (new unless noted) |
|---|---|---|
| §1 | No market fill earlier than `submit_ts + latency_ms`. A missing book cancels with no fill. Two-phase entry places stop and TP after the fill. Shadow label entry uses the post-latency touch. Replay stays deterministic. | `tests/unit/execution/test_paper_latency.py`: `test_market_fills_on_first_book_after_latency`, `test_book_before_due_is_ignored`, `test_no_book_within_bound_cancels`, `test_latency_zero_seam_fills_inline`, `test_pending_market_dropped_on_restore`. `tests/unit/execution/test_order_manager_pending.py`: `test_protection_placed_after_deferred_fill`, `test_stop_deadline_counts_from_fill`, `test_pending_entry_counts_toward_limits`. Updated: the §1 list. `test_replay_is_deterministic` must still pass. |
| §2 | The nightly loop cannot read into an active seal. Seals cannot be rewritten or opened twice. Proposals carry `seal_id`. | `tests/unit/review/test_seal.py`: `test_create_is_exclusive`, `test_load_into_seal_raises`, `test_run_nightly_clamps_to_seal_start`, `test_evaluate_twice_raises`, `test_unchanged_window_writes_no_proposal`. |
| §3 | Every proposal records `n_trials_run` and `n_trials_cumulative`. Gate LCB uses `z_K`. K resets only at a new seal. | `tests/unit/review/test_trials.py`: `test_ledger_is_append_only`, `test_cumulative_counts_within_seal`, `test_bonferroni_z_increases_with_k`, `test_noise_still_never_moves_the_gate` (extends `tests/unit/review/test_review_overfitting.py`). |
| §4 | Each of the 5 items returns pass/fail/n-a with a reason. Each check is shown to **fail** on a planted leak. | `tests/leak/test_leak_future_data.py` (plant one future tick → prefix invariance fails), `test_leak_entry_timing.py` (an inline-fill exchange fails; the latency exchange passes), `test_leak_universe.py` (adding a 3rd symbol without a universe file fails), `test_leak_fit_window.py` (an artifact fitted past the seal fails), `test_leak_tuned_on_test.py` (a proposal with `trainable_end` > seal start fails). |

## 6. Risks

- Deferred fills change replay PnL and trade counts. Earlier Gate 4/4a numbers are not comparable across the change.
  Reports must print the fill-model version.
- Price can cross the stop during the latency window. The stop then fills on placement (existing `submit` →
  `on_book(top)` path). That is realistic, not a bug, but it lowers paper results.
- Two-phase entry touches the L7 stop-deadline path, which is the most safety-critical code in execution. It needs
  adversarial review (Gate 5) with a specific focus on the naked-position window.
- A seal freezes the nightly loop's trainable data for N days, by design. Bonferroni with growing K can make
  proposals impossible within an epoch, also by design.
- The seal protects against the automated loop, not the operator's eyes. Dashboard and session reports still show
  live PnL.

## 7. Out of scope

- Walking L2 depth, partial fills and queue position for makers. The touch-plus-slippage model stays.
- Any live adapter or venue work (CLAUDE.md venue status).
- DSR as a gating statistic, purged k-fold or CPCV.
- Point-in-time universe data (only a tripwire here).
- Changes to R1's pre-registered rules (specs 10–11).
- Applying any candidate to `config/`.

## 8. Open decisions for the operator

1. Latency value: keep spec 01's 250 ms default, or set it from measured Jev ensemble latency plus a venue
   allowance? **[UNVERIFIED - REQUIRES LIVE FEED]** for any venue figure.
2. `max_fill_wait_ms`: use the 5 s book staleness bound, or something shorter?
3. Seal length N days and first `start_ts`. Should N match the W3 14-day shadow period?
4. Family alpha for Bonferroni: 0.05? And does K count per family (gate vs calibration) or jointly?
5. Should `analyze_day` (descriptive session summary, `src/review/analyzer.py`) be exempt from the seal, or also
   clamped?
6. Regenerate the replay fixtures and expectations in one "W4 fill model" commit, accepting that earlier Gate 4
   figures are superseded?
7. Should the harness (§4) be a hard prerequisite for W2/R1 paper only, or also run in CI on every PR?
