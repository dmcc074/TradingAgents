# 17 — P1: Paper fill ids are reused on a fresh account (Phase 1: Spec)

Status: **APPROVED at Gate 1 (2026-12-08)**, D1 = yes (subject to the Phase 2 check in §5).
Origin: found by the W8 Phase 5 review (specs/15 §2a, on PR #3), confirmed in code 2026-12-08. A pre-existing trader
bug that W8 does not depend on. Branch `p1/fill-id-reuse` from `main`.

## 1. The bug

- `PaperExchange` numbers fills `paper-%08d` from `self._n`, which starts at 0 (`src/execution/paper.py`).
- Only the **restore** path raises it: `restore_state(..., min_fill_seq=journal.max_fill_seq("paper-"))`.
- `load_and_restore` returns `None` **before** that when there is no saved state (`src/trader/state_store.py`, the
  `raw is None` branch). The trader then starts a fresh account with `_n = 0`.
- `Journal.write(FillRecord)` is `INSERT OR REPLACE` keyed on `fill_id` (`src/common/journal.py`). So the new
  account's `paper-00000001` **silently overwrites** the old account's `paper-00000001`, and so on.

This happens on **every start without saved state while the journal already holds fills**:
- after `--reset-state` (README step 7: a 15 % drawdown HALT or a refused restore);
- after a crash before the first state save of a run that had already filled.

## 2. Impact

- **Audit history is lost.** The previous account's fill rows are replaced. The archived `trader_state` survives,
  but the fills behind it do not.
- **Nothing else is corrupted that we found.**
  - The dashboard and digest filter trades by the account epoch, so they show the new account correctly.
  - `orders` are keyed on decision-derived ids, which are not reused.
  - `outcomes` / Brier use `decision_id`.
  - W8's cursor keys on insertion order, so an overwritten row is alerted as a new fill.
- **Not recoverable from the journal.** Rows already overwritten may exist in `ta-backup` copies from before the
  reset. Check on the server whether a reset ever happened:
  `sqlite3 -readonly /var/lib/tradingagents/data/journal.sqlite3 "SELECT saved_ts, reset_ts FROM trader_state_archive"`.
  No rows means nothing was overwritten.

## 3. Invariants for the fix

| # | Invariant | Test |
|---|---|---|
| F1 | A fill id is **never reused** within a journal, on any start path. | Fresh start with fills already journaled → the first new fill is `max + 1`. `--reset-state` then start → no old row changes. |
| F2 | The restore path keeps today's behaviour (`max(saved fill_seq, journal max)`). | Existing `tests/unit/test_restart_persistence.py` stays green. |
| F3 | Seeding only ever **raises** the counter, and only on a fresh exchange. | Unit test on `PaperExchange`. |
| F4 | No change to sizing, risk, gates, orders or the live guard. | Diff is limited to `paper.py`, `state_store.py` (and `journal.py` if D1 = yes), plus tests. |

## 4. Proposed fix

In `load_and_restore`, on the no-saved-state branch, seed the fresh exchange from
`journal.max_fill_seq("paper-")` before returning `None`. Do this through a small `PaperExchange.seed_fill_seq(n)`
that refuses a non-fresh exchange and never lowers `_n`. Startup notes gain one line ("fresh paper account; fill
ids continue after paper-000000NN"), so the trader log shows it.

## 5. Operator decision

| # | Question | Recommendation |
|---|---|---|
| D1 (**DECIDED: yes**) | Also make the journal **refuse to silently overwrite** a fill? An identical re-write stays a no-op. A *different* fill arriving with an existing id keeps the original row and raises a CRITICAL escalation, so a future bug of this kind is loud instead of silent. | **Yes**, if Phase 2 confirms nothing relies on overwriting a fill with different content (the upsert's purpose is idempotent re-writes). If something does, record it and fall back to the seed fix only. |
