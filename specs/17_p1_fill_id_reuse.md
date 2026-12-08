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

---

# Phases 2–3: Architecture + Implementation Plan (combined; APPROVED at Gate 2/3, 2026-12-08)

## 6. Phase 2 findings (2026-12-08)

- **D1 check:** nothing relies on overwriting a fill with different content.
  - Fills are written exactly once, by `DecisionPipeline._sync_fills` (`src/trader/loop.py`), from
    `PaperExchange.drain_fills()`, which hands each fill out once.
  - No other `src/` path writes a `FillRecord`.
  - D1 therefore goes ahead.
- **Escalation kind:** `EscalationEvent.kind` is a closed `Literal` in `specs/schemas.py`. The existing
  `reconciliation` kind is defined, unused today, and means exactly this: the journal disagrees with what the
  exchange produced. No schema change is needed.
- Escalations are journal-only. They surface in the dashboard attention list, `src/trader/status.py`, the nightly
  analyzer and the W5 digest, and trigger no automatic action.
- The existing `test_fill_ids_never_collide_after_a_restart` covers only a restart **with** saved state, which is
  why the fresh path went unnoticed.

## 7. Design

| Piece | Change |
|---|---|
| `src/execution/paper.py` | New `seed_fill_seq(n: int) -> None`. It raises `RuntimeError` unless the exchange is fresh (same rule as `restore_state`) and `ValueError` if `n < 0`. It sets `_n = max(_n, n)`, so it never lowers the counter. |
| `src/trader/state_store.py` | In `load_and_restore`, on the `raw is None` branch: `n = journal.max_fill_seq(FILL_PREFIX)`, call `p.exchange.seed_fill_seq(n)`, and log `fresh paper account; fill ids continue after paper-%08d` (only when `n > 0`). Then `return None`, so callers are unchanged. |
| `src/common/journal.py` | `write(FillRecord)` becomes insert-if-absent. An identical re-write (same JSON) does nothing. A different fill with an existing id **keeps the original row** and writes `EscalationEvent(kind="reconciliation", severity=CRITICAL, symbol=…, decision_id=None, ts=fill.ts, detail="fill id <id> already journaled with different contents; original kept, new fill NOT recorded", dedupe_key="reconciliation:fill_id_conflict")`, plus a `log.critical`. With the seed fix this is a tripwire that should never fire. |

Not changed: sizing, risk, gates, orders, live guard, schemas, the restore path (F2/F4).

## 8. Tasks (test-first, one commit each)

- **T1 `seed_fill_seq`** (`tests/unit/execution/test_paper_and_costs.py`):
  - the next fill id is `paper-{n+1:08d}`;
  - it never lowers the counter;
  - it refuses a non-fresh exchange and a negative `n`.
- **T2 fresh start continues numbering** (`tests/unit/test_restart_persistence.py`):
  - with fills journaled and **no** saved state (after `reset_state`, and after a run that never saved), a
    restarted world's first fill is `max + 1`;
  - every pre-existing fill row is byte-identical afterwards;
  - an empty journal still starts at `paper-00000001`;
  - the restore-path tests stay green (F2).
- **T3 journal tripwire** (`tests/unit/test_restart_persistence.py` or a journal unit test):
  - an identical re-write is a no-op with no escalation;
  - a different fill with an existing id keeps the original JSON and journals exactly one CRITICAL `reconciliation`
    escalation, and a second conflict in the same hour increments its count (dedupe);
  - the escalation shows on the dashboard snapshot's attention list.
- **T4** Full suite, short self-review (a small diff, so no separate review agent unless you want one), then
  commit and open a PR to `main`.

Operator follow-up (no code): run the `trader_state_archive` query in §2 on the server, to know whether any history
was already overwritten.
