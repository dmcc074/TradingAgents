# TradingAgents: operator runbook

An autonomous BTC/ETH engine for **paper trading only**. Code owns all data, features, sizing, risk and orders.
The Reflex model (Jev) only answers typed questions, and the deterministic risk layer can veto every answer
(spec `specs/01_system_spec.md`, architecture `specs/02_architecture.md`). Live trading is **unreachable** in this
build: there is no live venue adapter, and `EXECUTION_MODE=live` exits with code 3 before any network call.

Three processes run 24/7:

| Process | Command | Secrets | Writes |
|---|---|---|---|
| Recorder (public market data) | `python -m src.recorder --data <DATA>` | none | `<DATA>/events/`, `<DATA>/recorder/status.json` |
| Paper trader | `python -m src.main` | `TYPESAFE_API_KEY` | `<DATA>/journal.sqlite3`, `<DATA>/jev_cache.sqlite3` |
| Nightly review (00:30 UTC) | `python -m src.review.nightly_postmortem --journal <DATA>/journal.sqlite3` | none | `candidates/`, `reports/` only; the journal is opened read-only |

`<DATA>` is `TA_DATA_DIR`. It must be a local path, **not inside OneDrive**, because sync can lock SQLite files.

---

## 1. One-time setup

1. Install dependencies: `uv sync --frozen`. On the Windows dev PC, TLS is intercepted, so use
   `uv --system-certs ...` for every `uv` command. Never disable certificate verification.
2. `copy .env.example .env` (Windows) or `cp .env.example .env`, then set:
   - `TYPESAFE_API_KEY=...` (never commit `.env`)
   - `TA_DATA_DIR=C:\ta-data\data` (Windows) or `/var/lib/tradingagents/data` (Ubuntu)
   - `KILL_SWITCH_PATH`: optional, defaults to `<project>/KILL_SWITCH`. Relative paths resolve against the
     project root.
   - Leave `EXECUTION_MODE=paper` and `LIVE_TRADING_CONFIRMED=false`.
3. Synchronise the clock. The trader runs DEGRADED while `|local − exchange| > 500 ms` and re-checks every 60 s
   until it is fixed.
   - Windows (admin prompt): `w32tm /resync`
   - Ubuntu: `timedatectl set-ntp true`
4. Check the resolved configuration (it prints no secrets):
   `uv run --system-certs python -m src.main --print-config`

## 2. Start the 24/7 paper loop

### Ubuntu server (the 24/7 target)
Follow `deploy/ubuntu/README.md`. In short:
```
sudo cp deploy/ubuntu/ta-*.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload
sudo systemctl enable --now ta-recorder ta-trader ta-nightly.timer
```
systemd restarts the recorder always. It restarts the trader on failure, **except** after exit 1 (HALTED),
exit 2 (REFUSED) or exit 3 (live refused): those wait for you.

### Windows dev PC
Use two terminals from the project root, with `TA_DATA_DIR` set in `.env`:
```
uv run --system-certs python -m src.recorder --data C:\ta-data\data
uv run --system-certs python -m src.main
```
Nightly review, once a day after 00:00 UTC (or schedule it in Task Scheduler):
```
uv run --system-certs python -m src.review.nightly_postmortem --journal C:\ta-data\data\journal.sqlite3
```

### What a healthy start looks like
- `preflight` log lines report config, kill switch, data_dir, tls, clock_skew and jev, each `ok`. A `FAIL` on a
  non-critical check starts the trader DEGRADED (no new entries). A critical failure exits with code 2.
- `restored state saved ...` (or `no saved state: fresh paper account`). Restarts resume the drawdown ladder, the
  daily-loss pause, cooldowns and the paper account with its stops.
- **No decisions for about 4 hours.** Features need 49 closed 5-minute bars of warm-up. After that, Jev is called
  only when the wake-up filter fires (a shock, a regime shift, an open position, or the hourly heartbeat).
- **Few or no trades is expected.** At Kraken Tier 1 UK spot fees (122–162 bp round trip), a take-profit only
  covers costs when 5-minute ATR exceeds about 41–54 bp. See the open strategy decision in §7.

## 3. Monitoring

```
uv run --system-certs python -m src.main --status          # human-readable
uv run --system-certs python -m src.main --status --json   # for scripts; exit 0 = healthy, 1 = needs attention
```
It is read-only and safe beside a running trader. It shows the mode and since when, cash, HWM, drawdown tier, the
daily pause, open positions **with their resting stop/TP**, decisions, fills and escalations in the last 24 h,
recorder health and the kill switch.

| `--status` attention line | Meaning | Action |
|---|---|---|
| `mode DEGRADED: clock: ...` | clock skew > 500 ms or unmeasurable | resync the clock; clears itself within ~60 s |
| `mode DEGRADED: reflex: ...` | ≥ 3 Jev fallbacks in a row | check the API key, quota and network; the trader probes Jev hourly and recovers by itself |
| `mode DEGRADED: preflight: ...` | another preflight warning (e.g. data dir inside OneDrive, TLS) | fix the cause, then restart the trader |
| `mode DEGRADED: unprotected: ...` / `position(s) without a resting stop` | an entry could not get its stop/TP and the flatten failed | inspect the position now; flatten it via the kill switch if in doubt; restart after review |
| `mode PAUSED_DAILY` | daily loss ≥ 3 % | none; it resumes at 00:00 UTC |
| `mode REDUCE_ONLY` / `drawdown tier reduce_only` | drawdown ≥ 10 % from HWM | Brain review; see §5 |
| `mode HALTED` / `drawdown tier halt` | drawdown ≥ 15 % or kill switch | see §4 |
| `CRITICAL escalations in 24 h: ...` | see the escalation kinds below | read the journal row, then act |
| `recorder unhealthy or stale` | the recorder reports unhealthy (no events for > 60 s, or < 2 GB free), or its status file is > 2 min old (the recorder is not running) | check the recorder process/logs and disk space |

Escalation kinds (`escalations` table in the journal): `low_confidence`, `crisis` (blocked for Brain review),
`fallback`, `token_budget`, `disagreement_high` (Reflex health), `risk_danger`, `stop_missing`, `reconciliation`
(execution safety), `drawdown_step_down`, `brain_review_drawdown`, `drawdown_halt`, `daily_loss_halt`,
`kill_switch` (L8 ladder). They are de-duplicated per hour.

Logs: `journalctl -u ta-trader -f` and `journalctl -u ta-recorder -f` on Ubuntu, or the terminal on Windows.
Daily reports land in `reports/nightly_YYYY-MM-DD.md`.

## 4. Kill switch (emergency stop)

Trigger it. The trader flattens every position and goes HALTED within about 1 s, then exits with code 1 and is
not auto-restarted:
```
touch /var/lib/tradingagents/KILL_SWITCH                       # Ubuntu
New-Item -ItemType File C:\path\to\KILL_SWITCH                 # Windows: the path --print-config shows
```
The 15 % drawdown halt trips the same file automatically.

Recover only after you have reviewed the cause:
1. `python -m src.main --status`, then read the journal's `escalations`, `ladder_events` and `mode_transitions`.
2. Remove the kill-switch file.
3. If a **15 % HALT** is recorded, the trader refuses to start (exit 2) until you reset the saved state. Removing
   the file alone is not a reset:
   ```
   python -m src.main --reset-state --confirm     # archives trader_state; the next start is a fresh paper account
   ```
   On Ubuntu, run it as `ta` with the trader's environment (see `deploy/ubuntu/README.md` §7).
4. Start the trader again.

## 5. Reduce-only (10 % drawdown)

New entries stop; stops, take-profits and time stops still run. The operator-acknowledge command for leaving
REDUCE_ONLY in a running process is **not built yet**. Today, the way out after a Brain review is to stop the
trader and run `--reset-state --confirm`. Note that this also resets the paper account.

## 6. Promoting reviewed candidates

The nightly review **never** changes `config/`. It writes, per UTC day:
- `candidates/calibration_YYYY-MM-DD.json`: an isotonic map from Jev's direction probability to a calibrated
  win probability.
- `candidates/proposal_YYYY-MM-DD.json`: the calibration verdict plus a risk-limit proposal (`changes` is the diff
  against the current limits).
- `reports/nightly_YYYY-MM-DD.md`: Brier overall / per regime / per origin, reliability bins, session stats.

Promote **only** when all of these hold in the proposal file:
- `"dry_run": false`, the file name does not start with `dryrun_`, and `"origin": "shadow:jev"`.
- `calibration.eligible_for_promotion` is `true`. That requires ≥ 300 **independent** outcomes (one per symbol per
  1 h label horizon), and a map fitted on the first 70 % that beats raw probabilities on the last 30 %
  (`brier_calibrated_holdout < brier_raw_holdout`).
- For a gate change, `risk_limits.reason` says it passed the training lower confidence bound **and** the holdout.
  It is still a hypothesis: 8 gates were tried.

Procedure:
1. `git checkout -b promote/YYYY-MM-DD`
2. Calibration: copy `candidates/calibration_YYYY-MM-DD.json` to `config/calibration.json`.
3. Thresholds: apply only the keys listed under `risk_limits.changes` to `config/risk_limits.toml`. The validators
   reject anything outside the locked L8 envelope.
4. `uv run --system-certs pytest tests -q`. All tests must pass.
5. Commit with your approval, then restart the trader. At startup it **refuses** (exit 2) a calibration whose
   `model_id` or question set differs from the pinned Jev model (`config/reflex.toml`). A promoted dry-run map
   (`model_id: dryrun:...`) can never be used.

Until a calibration is promoted, paper sizing runs in cold start: a fixed 0.1 % risk per trade, and only when the
take-profit net of round-trip costs is positive.

## 7. Replays, dry runs and research

```
# Offline replay of recorded events (no Jev calls). --arm rule_baseline | random | jev-cache
uv run --system-certs python -m src.backtest C:\ta-data\data\events --arm rule_baseline --profile uk_spot_market

# Nightly dry run on a replay journal (non-Jev origin → dryrun_* files, never promotable)
uv run --system-certs python -m src.review.nightly_postmortem --journal data\replays\<file>.sqlite3 ^
    --origin shadow:rule_baseline --day YYYY-MM-DD --candidates-dir data\dryrun\candidates --reports-dir data\dryrun\reports
```
Replays write their own journals under `data/replays/` and never touch the live journal or `config/`.

**Gate 4a edge report.** One command runs every arm × cost profile over the recorded events and writes
`reports/04a_edge_eval.md`: trades, mean PnL per trade with a bootstrap 95% CI, final equity, gate pass rate,
abstention rate and ensemble disagreement:
```
uv run --system-certs python -m src.review.edge_cli /var/lib/tradingagents/data/events
```
It adds the `jev-cache` arm only when `data/jev_cache.sqlite3` exists (`--cache` to point elsewhere). It never says
GO: the verdict is `INSUFFICIENT SAMPLE` until every arm has ≥ 100 trades (`--min-trades`), `NO JEV ARM` without
a cache, and otherwise `SAMPLE SUFFICIENT: operator go/no-go`.

**W0 structure grid (offline, `specs/05_w0_structure_grid.md`).** Before any signal work, this measures how much
win-rate lift a signal would need for each bracket shape (stop, TP/stop, horizon) under each cost profile, using
signal-free entries on checksum-verified Binance spot 5 m history (public data, no secrets):
```
uv run --system-certs python -m src.backtest.structure_cli --symbols BTC ETH --from 2023-12 --to 2026-11
```
Data goes to `TA_DATA_DIR/history/` (it refuses a path inside the repo). It writes
`reports/w0_structure_grid_<from>_<to>_<digest>.{md,csv}` create-only and never touches `config/`. Verdicts are
CANDIDATE / MARGINAL / INFEASIBLE, never GO. `--offline` reuses the cache only; `--stops/--ratios/--horizons` and
`--stride 1` re-check chosen cells.

**Open strategy decision.** At Kraken Tier 1 UK spot fees, the 1 h-horizon strategy rarely covers its round trip
(`research/finalists/BTC.md` §4). Choose a longer horizon with wider stops, or a cheaper venue/fee tier, before
any live-venue work. The Gate 4a edge evaluation needs ≥ 300 resolved samples from the recorder.

## 8. Exit codes

| Code | Meaning | Auto-restart (systemd) |
|---|---|---|
| 0 | clean stop (SIGTERM / Ctrl+C) | no |
| 1 | HALTED (kill switch or 15 % drawdown) | **no**, needs review |
| 2 | REFUSED: critical preflight failure, unusable saved state, recorded HALT, or calibration for another model | **no**, needs review |
| 3 | live trading requested; refused (no live venue in this build) | **no** |

Tests: `uv run --system-certs pytest tests -q`. Live Jev tests are opt-in with `TA_RUN_LIVE=1` and spend API calls.

## 9. 24/7 Paper Soak & Operations Runbook (Ubuntu)

Day-to-day operation of the server units (`deploy/ubuntu/`). Nothing in this section changes thresholds, risk
limits or strategy logic. When the system looks idle, check that it is alive; do not loosen a gate.

### 9.1 Watchlist-only (`crisis` regime): checking it is alive

While Jev classifies the market as `crisis`, every entry is blocked and journaled as a `crisis` escalation for
Brain review. In a crisis drawdown, **zero fills is expected behavior**, not a fault. Do **not** lower
`confidence`, `setup_quality` or regime gates to get trades. Instead, check that both processes are alive:

```
# Both units active, not restart-looping
sudo systemctl status ta-recorder ta-trader --no-pager

# Recorder: event files under the data dir are still being written (hourly files, sealed to .jsonl.gz)
sudo find /var/lib/tradingagents/data/events -type f -mmin -5 | head
sudo cat /var/lib/tradingagents/data/recorder/status.json        # refreshed every ~30 s

# Trader: recent log output, and no exit/HALT lines
sudo journalctl -u ta-trader --since "1 hour ago" --no-pager
sudo journalctl -u ta-recorder -n 20 --no-pager
```

The trader's heartbeat (latest mode transition, wake check, decision or metrics bucket in the journal) is shown in
the dashboard header (`running · <clock> · hb <age>`; the mascot's eyes close when it goes stale, §9.4). `--status` (§3) shows the mode, decisions in the last 24 h and
recorder health. A stale heartbeat, or `recorder unhealthy or stale`, is a fault. "Decisions with regime `crisis`
and no fills" is not.

### 9.2 7–14 day calibration soak

Leave `ta-recorder`, `ta-trader` and `ta-nightly.timer` (00:30 UTC) running **uninterrupted for 7–14 days**:

```
sudo systemctl enable --now ta-recorder ta-trader ta-nightly.timer
systemctl list-timers ta-nightly.timer --no-pager      # next run is 00:30 UTC
```

Why this long:
- **Continuous 5-minute history.** Every trader restart costs about 4 h of warm-up (49 closed 5-minute bars).
  Recorder gaps are journaled and weaken the replay and edge evaluation (§7).
- **Resolved Brier labels.** Promotion needs ≥ 300 *independent* resolved outcomes, at most one per symbol per
  1 h label horizon (§6). With two symbols that is at most 48 a day, so it takes at least ~7 days of unbroken
  running, and longer when the wake-up filter skips hours.

During the soak, read `reports/nightly_YYYY-MM-DD.md` each morning. Do not promote anything from `candidates/`
until `calibration.eligible_for_promotion` is `true` (§6). Avoid deploys and restarts in this window. If you must
restart, note the time so the gap can be explained in review.

### 9.3 Incident & HALT triage (exit codes 1 and 2)

systemd does **not** restart the trader after exit 1 (HALTED) or exit 2 (REFUSED) (§8). Always read the cause
before touching anything:

```
sudo journalctl -u ta-trader -n 50 --no-pager
```

1. Review the logs and the journal (`--status`, then the `escalations`, `ladder_events` and `mode_transitions`
   tables; §4).
2. Only then remove the kill switch: `sudo rm /var/lib/tradingagents/KILL_SWITCH`.
3. If a **15 % drawdown HALT** is recorded, removing the file is not enough. The trader refuses to start (exit 2)
   until the saved state is reset. Run the reset as `ta` with `/etc/tradingagents/trader.env` sourced, so it
   finds the right journal:
   ```
   sudo -u ta bash -c 'set -a; . /etc/tradingagents/trader.env; cd /opt/tradingagents && .venv/bin/python -m src.main --reset-state --confirm'
   ```
   This archives `trader_state`, and the next start is a fresh paper account.
4. `sudo systemctl start ta-trader`, then confirm `preflight ... ok` lines in `journalctl -u ta-trader -f`.

A HALT during a calibration soak (§9.2) breaks its continuity. Record it in the review notes.

### 9.4 Dashboard port override & Windows SSH tunnel

The dashboard defaults to `127.0.0.1:8080` (the code default and `deploy/dashboard.service`; a test asserts it).
If another service on the server already uses 8080 (e.g. qBittorrent's web UI), override the port in the
environment file instead of editing the unit:

```
sudo cp deploy/dashboard.env.example /etc/tradingagents/dashboard.env    # sets DASHBOARD_PORT=18080
sudo systemctl restart ta-dashboard
sudo ss -ltnp | grep 18080                                              # should show 127.0.0.1:18080
```

`DASHBOARD_HOST` must stay loopback: the app refuses anything else (exit 2). Ports must be in 1024–65535.

On the Windows PC, add a host block to `%USERPROFILE%\.ssh\config` (fill in your own host name and user):

```
Host dmccserver
    HostName <server-hostname-or-ip>
    User <your-ssh-user>
    LocalForward 18080 127.0.0.1:18080
```

Then run `ssh dmccserver` (or `ssh -N dmccserver` for a tunnel without a shell) and open http://127.0.0.1:18080.
The dashboard has no authentication. Never expose it beyond loopback; the SSH tunnel is the access path.

Reading the page: the left rail is one card per stage (recorder → wake filter → Jev → risk gates → sizer →
executor → journal → equity → you), each with the rule it never breaks and its latest action; a card glows when
that action changes. *Live flow* animates new events through the pipeline. The *Log* and `tail -f` panels list the
last 24 h newest-last, and every row carries its reason: `SKIP` (stagnant bars, collapsed per run), `FILTERED` /
`ESCALATE` (gate code + detail), `ENTER` (notional as a share of equity), `HOLD` (fallback), `PENDING` /
`UNGATED` (a Jev decision with no gate verdict: in flight, or the risk engine failed), `EXIT` (net P&L), `MODE`.
*Result* scales start vs now against the 15 % hard-halt level. Positions, all trades and Jev telemetry are under
*Desk*, with the equity and drawdown curves. The theme follows the OS on first visit; the `theme` button switches it and the choice is remembered.

### 9.5 Alerts, journal backups and event retention

Optional ops units (`deploy/ubuntu/README.md`, *Alerts, backups and event retention*):
- `OnFailure=` alerts post to a webhook you choose (`ALERT_WEBHOOK_URL` in `/etc/tradingagents/ops.env`). They fire
  on trader exits 1/2/3, so an unattended HALT no longer goes unnoticed.
- `ta-backup.timer` takes a daily integrity-checked online backup of `journal.sqlite3`. The journal holds the soak's
  trades, calibration labels and `trader_state`.
- `ta-retention.timer` is off by default. Leave it off during the soak and the Gate 4a evaluation.

Installing them needs only `daemon-reload`, which does not restart the trader or recorder, so it is safe mid-soak.
