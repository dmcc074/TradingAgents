# 15 — W8 Trade Alerts: Architecture + Implementation Plan (Phases 2–3 combined)

Status: **APPROVED at Gate 2/3 (2026-12-07); Phase 5 review APPROVED (2026-12-08).** Renumbered 11/12 → 14/15 to avoid clashing with main's 11_r1 / 12_w4. Spec: `specs/14_w8_trade_alerts.md` (approved
2026-12-07, D1–D3). Phases 2 and 3 are combined, as in W5: the work is one polling job, one small extraction and
one unit file. Approval of this document covers both gates.
Branch `w8/trade-alerts` (from `w5/operator-ops`, which W8 builds on). Test-first per task (RED through
`tests.conftest.impl` or a missing file, then green), one commit per task. Run with `uv run --system-certs`.

## 1. Architecture

### 1.1 Placement

| Piece | File | Runtime | Why there |
|---|---|---|---|
| ntfy publish client | `src/ops/ntfy.py` (extracted from `src/ops/digest.py`) | project venv, stdlib only inside | One publish path for the digest and the trade bot (no-redirect, no-proxy opener, URL check, token never logged). The digest keeps its behaviour; its tests stay green unchanged. |
| Trade notifier | `src/ops/tradebot.py` | project venv | Needs `src.dashboard.reader` (`connect_ro`, `rebuild_trades`, `DashboardReader`) for P&L parity (T5). Not safety-critical, so the venv is fine. The kill path stays stdlib-only in `ta_killbot.py`. |
| Trade fill ids | `src/dashboard/reader.py` `rebuild_trades` + `DashboardReader.closed_trades(db)` | pure | Additive: each trade dict gains `entry_fill_id` and `exit_fill_id`, so an exit fill maps to its round trip exactly. They are **not** added to the page's trade rows: that would break the page's 50 KB payload budget (found in T2). The notifier reads them through `closed_trades`. |
| Unit | `deploy/ubuntu/ta-tradebot.service` | systemd, long-running | Beside the W5 units. |
| Config | `deploy/ubuntu/ops.env.example` | env | New keys `TA_TRADES_TOKEN`, `TA_TRADES_TOPIC`, `TA_TRADES_POLL_S`, `TA_TRADES_BURST_MAX`. |

Import rules (AST tests, extending W5's `src/ops/` rule): `src/ops/tradebot.py` and `src/ops/ntfy.py` may import
`src.dashboard.reader` and `src.common.*` only. They must not import `src.execution`, `src.trader`, `src.risk`,
`src.reflex`, `src.state`, `src.backtest` or `src.recorder`. Nothing in `src/` imports `src.ops`.

### 1.2 Data access (read-only, one short-lived connection per poll)

Every poll opens `connect_ro(journal)`, runs the queries below and closes it, so it never holds a long read
transaction against the trader's WAL.

- **New fills** after the cursor, in journal insertion order, at most `BURST_MAX + 1` rows:
  `SELECT f.rowid, … FROM fills f LEFT JOIN orders o … WHERE f.rowid > ? ORDER BY f.rowid LIMIT ?`.
  The cursor is `(fill_seq = rowid, mode_id)`. *Revised at Phase 5 (review M1):* the plan first used `(ts, fill_id)`,
  but fill timestamps are the trader's wall clock, so a clock stepped backwards would hide a fill behind the cursor
  for ever. Insertion order does not depend on the clock. Nothing VACUUMs the journal; if something did and
  renumbered rows, the cursor would sit ahead of the journal and the loud re-anchor fires. Fills and mode changes are
  interleaved by time for reading, but each table keeps its own commit order (a merge, not a sort), so a failed send
  part-way through a batch never leaves a lower-numbered event behind the cursor.
- **Bracket prices** for an entry: `SELECT leg, status, json FROM orders WHERE decision_id = ? AND leg IN
  ('stop','tp')`. These give `trigger_px` (stop) and `limit_px` (tp). A row with status `rejected` (a failed submit,
  journaled with the same leg) is shown as `stop REJECTED` and makes the alert high priority, never as a price
  (review M2).
- **Signal**: `SELECT source, confidence FROM decisions WHERE decision_id = ?`.
- **Mode events** after the cursor: `SELECT id, ts, from_mode, to_mode, reason FROM mode_transitions WHERE id > ?
  ORDER BY id LIMIT ?`. Here `id` is an `INTEGER PRIMARY KEY` and stable.
- **Mode label** (T6): the `to_mode` of the latest transition into `PAPER_RUNNING` or `LIVE_RUNNING`, giving
  `PAPER` or `LIVE`. With none, the label is `MODE?`, which is visible and never guessed.
- **Exit P&L and equity**: only when a batch contains a fill that reduces a position:
  - `DashboardReader(cfg).closed_trades(db)` gives the round trip, matched on `exit_fill_id`;
  - one `snapshot()` per batch gives `account.equity` / `daily_pnl`.

  Both use exactly the dashboard's arithmetic (T5).
  Cost: one pass over the fills since the account epoch per exit batch. That is acceptable at a few exits a day,
  and the same work the dashboard does per page load.

### 1.3 Module shape (`src/ops/tradebot.py`)

Pure core (no network, unit-tested with a temporary SQLite journal written through `src.common.journal.Journal`):
- `Config.from_env(env, root) -> Config | None`. `None` when `TA_TRADES_TOKEN` is empty (T8: exit 0).
  - Fields: `url` (`ntfy.check_url`; invalid → exit 2), `token`, `topic` (default `ta-trades`), `poll_s`
    (default 5, range 2–60), `burst_max` (default 10, range 1–50), `state_path` (`TA_OPS_STATE_DIR` +
    `/tradebot.json`), and `dash` (`src.dashboard.reader.load_config(env, root)` for journal path and slippage).
- `Cursor(fill_ts, fill_id, mode_id)`, with `load(path)` / `save(path)` (tmp + fsync + `os.replace`, as in
  `digest._mark_sent`). A corrupt or missing file returns `None`.
- `read_batch(db, cursor, burst_max) -> Batch(fills, modes, label, truncated)`.
- `anchor(db) -> Cursor`: the newest fill and mode id. Used on first start, and when the journal has moved
  backwards (cursor beyond the newest fill, e.g. restored from backup). Both send one line: "watching from
  <ts>" / "journal changed, re-anchored".
- `render_fill(fill, ctx) -> Message(title, body, priority, tags)`. The kinds are:
  - **opened** (`entry` leg): qty @ px, liquidity, fee, stop / TP if found, signal line. Priority default.
  - **added**: an entry fill on an existing position (partial fills).
  - **reduced**: a reducing fill that leaves a position open.
  - **closed (tp | stop | exit)**: net / gross P&L, fees, slippage, hold time, equity and day P&L. Priority is
    `high` for a stop, default otherwise.
- `render_mode(ev, label) -> Message`:
  - `HALTED` / `REFUSED`: urgent.
  - `DEGRADED` / `REDUCE_ONLY` / `PAUSED_DAILY`: high.
  - `PREFLIGHT → *_RUNNING`: "trader started", default.
  - Any other `→ *_RUNNING`: "resumed", default.
  - `BOOT → PREFLIGHT` is not sent.
- `render_summary(batch, snapshot) -> Message`. Used when more than `burst_max` events are pending (T3): event
  counts by kind, symbols, and the net P&L of the trades closed in the batch.
- Titles are **ASCII only** (`-` separators). urllib sends headers as Latin-1, and ntfy titles are headers. A test
  asserts `title.isascii()`. Bodies are UTF-8 and stay ≤ 1 KiB (test).
- Mode and fill events in one batch are sent in timestamp order, so a HALT reads after the flatten fills it
  caused.

I/O shell (injected for tests: `sender`, `clock`, `sleep`):
- `run(cfg, *, sender, clock, sleep) -> int`, the main loop:
  - Load the cursor, or `anchor()` + "watching" message.
  - Every `poll_s`: read a batch → send each message → `cursor.save()` **after each accepted send** (T4).
  - On a send failure: keep the cursor and back off 5 s → 10 → 20 → 60 s (cap). Events queue in the journal, and
    the burst rule collapses them when ntfy returns.
  - Journal missing or unreadable: log once per state change, keep polling. The trader may not have started yet.
- Exit codes:
  - 0: unconfigured.
  - 2: bad config, or token rejected (HTTP 401/403). The unit stops (`RestartPreventExitStatus=2`), then
    `OnFailure=` alerts.
  - 1: an unexpected crash. systemd restarts it after 30 s.
- Logs: one line per sent event (kind, symbol, fill id), with no token and no URL query.

`src/ops/ntfy.py`:
- `check_url(url) -> str`.
- `send(url, topic, token, title, text, priority, tags, *, log_prefix) -> SendResult` (`ok | rejected |
  failed`). `rejected` = HTTP 401/403, so the caller can stop.
- It also exports the no-redirect, no-proxy opener.
- `digest.py` calls it with `topic="ta-ops"` and `tags="bar_chart"`. Its observable behaviour is unchanged (its
  existing tests are the regression check).

### 1.4 Deployment (add-on to the running host, D3)

- **ntfy:** user `ta-trades` with **write-only** access to topic `ta-trades`, and its own token. The phone user
  gets **read-only** access to `ta-trades`. The topic is output only: nothing subscribes to it server-side, so a
  message there cannot cause any action.
- **`ta-tradebot.service`:**
  - Service: `Type=simple`, `User=ta`, `EnvironmentFile=-/etc/tradingagents/ops.env`, `TA_DATA_DIR` /
    `KILL_SWITCH_PATH` as in `ta-digest`, `Restart=on-failure`, `RestartSec=30`, `RestartPreventExitStatus=2`,
    `OnFailure=ta-alert@%n.service`.
  - Sandbox: `ProtectSystem=strict`, `ReadOnlyPaths=/var/lib/tradingagents`,
    `ReadWritePaths=-/var/lib/tradingagents/ops`, `IPAddressAllow=localhost` / `IPAddressDeny=any`,
    `MemoryMax=128M`, `Nice=10`.
  - Never `Requires=` the trader or ntfy.
- **Phone:** subscribe to `ta-trades` in the ntfy app. Optionally give it its own notification channel/sound in
  Android settings, so trades can be muted separately from `ta-ops` (D1).

### 1.5 Failure modes

| Failure | Effect | Handling |
|---|---|---|
| ntfy down / tailnet down | No alerts. Trading unaffected (T1). | Cursor held, backoff, burst summary on recovery. `ta-alert@` still fires on unit failure via its own path. |
| Token revoked | No alerts. | Exit 2 → unit stops → `OnFailure` alert. |
| Notifier crash loop | No alerts. | systemd restarts after 30 s; `StartLimitBurst=3` in 30 min turns a loop into a failed unit, which fires `OnFailure` (review I1). Trading unaffected. |
| Unparseable fill row | One fill's details lost. | Sent as "fill <id> unreadable" (high) and skipped; never raises, never blocks the queue (review I1). |
| Round trips cannot be rebuilt | No exit P&L. | Exit alerts say "P&L unavailable" instead of guessing. |
| ntfy refuses a message for good (4xx other than 401/403/408/429) | That one alert. | Skipped, logged, and noted in the next delivered message, so it cannot stall later alerts such as a HALT (review M3). |
| Cursor file corrupt | Events since the last good cursor may be skipped. | High-priority "cursor lost, alerts re-anchored", not the quiet first-start line (review M5). |
| Trader writes a fill while we read | None. | SQLite WAL snapshot isolation. The next poll picks up anything newer. |
| Journal restored from backup | Cursor ahead of data. | Re-anchor + "journal changed" message, no replay flood. |
| Account reset (`--reset-state`) | Old fills fall outside the new epoch. | Fills still alert by cursor. Exit P&L comes from the snapshot, which already respects the epoch. |
| Duplicate after crash between send and save | One repeated message. | Accepted (T4). The fill id in the body makes it recognisable. |
| Clock skew on the host | Wrong "held" durations. | Hold time is computed from fill timestamps, never from the notifier's clock. |

## 2. Implementation plan

### T1: Extract the ntfy client (`src/ops/ntfy.py`)
- Tests (new `tests/unit/test_ops_ntfy.py`):
  - `check_url` accepts loopback http and any https, and rejects others.
  - `send` posts topic/title/priority/tags with a Bearer token.
  - It follows no redirects and maps 401/403 → `rejected`.
  - It never prints the token (captured output).
- Move the code, and switch `digest.py` to it. `tests/unit/test_ops_digest.py` must pass **unchanged**.

### T2: Fill ids on round trips (`src/dashboard/reader.py`)
- Test: `rebuild_trades` sets `entry_fill_id` (first opening fill) and `exit_fill_id` (the fill that returns to
  flat). `closed_trades(db)` exposes them with the same net P&L as the page rows. The page payload is unchanged.
  Existing `tests/test_dashboard.py` stays green.

### T3: Notifier pure core (`src/ops/tradebot.py`)
- Tests (`tests/unit/test_ops_tradebot.py`, temporary journal built with `Journal` and real `FillRecord` /
  order rows):
  - `Config.from_env`: no token → `None`; bad URL → error; ranges are clamped or rejected.
  - Cursor round trip. A corrupt file → `None`.
  - `read_batch`:
    - ordering by `(ts, fill_id)`;
    - nothing returned at or before the cursor;
    - the `burst_max + 1` probe sets `truncated`;
    - mode rows after `id`.
  - `anchor`, and re-anchor when the cursor is beyond the newest fill.
  - Label: `PAPER` from `PAPER_RUNNING`; `MODE?` with no transitions; **never `LIVE` on a paper journal** (T6).
  - Rendering:
    - the kinds opened / added / reduced / closed-tp / closed-stop / closed-exit;
    - stop/TP lines are omitted when the order rows are missing;
    - the signal is labelled `conf`;
    - titles are ASCII; bodies ≤ 1 KiB.
  - Mode priorities: HALTED urgent, DEGRADED high, started / resumed default, BOOT→PREFLIGHT not sent.
  - **Parity (T5):** a scripted entry + TP exit gives the same net P&L in the message as
    `DashboardReader.snapshot()["trades"]`.
  - Burst summary when pending > `burst_max`.

### T4: Notifier I/O loop
- Tests with fake `sender` / `clock` / `sleep`:
  - first start anchors and sends "watching" without replaying old fills;
  - the cursor advances only after an accepted send, and a failed send repeats on the next poll;
  - backoff sequence 5/10/20/60;
  - `rejected` → exit 2;
  - no token → exit 0;
  - a missing journal keeps polling and logs once;
  - the token never appears in captured output.

### T5: Deployment artefacts + docs
- `deploy/ubuntu/ta-tradebot.service`.
- `ops.env.example` keys.
- README "Phone kill + daily digest" gains a "Trade alerts (W8)" subsection: ntfy user/ACL/token commands,
  enabling the unit, subscribing on the phone.
- `PHONE_SETUP.md` gains the subscription step.
- Tests (extend `tests/unit/test_ops_scripts.py` and `test_import_boundaries.py`):
  - the unit runs the venv python module and sets `RestartPreventExitStatus=2`, `OnFailure=`,
    `ProtectSystem=strict`, `IPAddressDeny=any` and `ReadOnlyPaths` on the data dir;
  - there is no `Requires=` on trader or ntfy;
  - the `src/ops` import boundary holds;
  - AST: `tradebot.py` writes only under its state path.

### T6: Full suite, adversarial review (Phase 5), then Phase 6 install on the running host
- Full `pytest` green, then a Phase 5 adversarial review (the `code-reviewer` agent plus a focused security
  pass on the token and sandbox). Findings fixed or explicitly accepted.
- **Phase 6 (operator, on the server):**
  - pull the branch;
  - create the ntfy user/token;
  - add the keys to `ops.env`;
  - `systemctl enable --now ta-tradebot`;
  - subscribe the phone.
- **Drill:**
  - the next paper fill arrives on the phone within ~10 s with the PAPER label;
  - `systemctl stop ntfy` for a minute queues alerts, and they are delivered (or summarised) after restart;
  - `systemctl restart ta-tradebot` does not replay old fills.

## 2a. Phase 5 review outcome (2026-12-08)

`code-reviewer` + own pass over `c94d37c..f41ff86`. No Critical. Fixed: I1 (crash loop without alert; bad rows),
M1 (clock step could hide a fill → insertion-order cursor), M2 (rejected stop shown as protection), M3 (permanent 4xx
stalled the queue), M4 (backlog summary ignored stop-outs), M5 (corrupt cursor re-anchored quietly), M6 (credentials
in `TA_NTFY_URL` would be logged → rejected), M7 (digest allowlist narrowed to `src.ops.ntfy`). Each fix has a test
that fails without it. Not taken: "nothing in `src/` imports `src.ops`" is already enforced
(`tests/unit/test_ops_digest.py`). Accepted: the AST write test counts `open` calls rather than proving the target is
the state path (the systemd sandbox enforces the same thing).
Pre-existing, outside W8 and not changed here: **P1**: after `--reset-state` a fresh paper account reuses fill ids
from `paper-00000001` and `INSERT OR REPLACE` overwrites the old account's fill rows (`state_store.load_and_restore`
returns before `min_fill_seq` is applied). W8 is unaffected (insertion-order cursor, epoch-filtered P&L), but audit
history is lost. Needs its own fix in the trader.

## 3. Estimate

T1–T2 small, T3 the bulk (rendering + parity), T4 small, T5 small. Six commits. No change to trader, risk,
execution or reflex code. The paper trader keeps running throughout, and W8 is installed beside it.
