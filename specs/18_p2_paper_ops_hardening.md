# 18 — P2: Paper ops hardening: false clock alarms, silent start failure, alerts that never arrive (Phase 1: Spec)

Status: **APPROVED at Gate 1 (2026-12-08)**: D1 = min of 7 samples, D2 = yes, D3 = keep both (no IP restriction).
Origin: the 2026-12-08 server bring-up. `ta-trader` had failed on every start since install (2026-12-06 22:33 UTC) and
nobody was told. After the fix it came up DEGRADED on a clock alarm although the clock was correct.
Branch `p2/paper-ops-hardening` from `main` (`5773e2f`). Paper only; no change to sizing, risk limits, gates, orders
or the live guard.

## 1. What happened (evidence, 2026-12-08)

| # | Fact | Source |
|---|---|---|
| E1 | `trader.env` held `TA_DATA_DIR=data` and `KILL_SWITCH_PATH=KILL_SWITCH` (the `.env.example` dev defaults). They resolve under `/opt/tradingagents`, which `ProtectSystem=strict` makes read-only. | server `trader.env`, `.env.example` lines 10–11 |
| E2 | `src/trader/main.py:77` calls `data.mkdir()` **before** preflight. The trader died with an `OSError` traceback (exit 1) on every start, 2026-12-06 22:33 → 2026-12-08 00:45. | `journalctl -u ta-trader` |
| E3 | `OnFailure=` fired, but `ta_alert.py` logged `ALERT_WEBHOOK_URL not set; nothing sent`. It accepts only `https://` URLs and sends no auth header, so it **cannot** post to the W5 ntfy (`http://127.0.0.1:8090`, deny-all, token auth). No failure alert of any unit can reach the phone today. | `journalctl -u 'ta-alert@*'`, `ta_alert.py` |
| E4 | After the fix, preflight read clock skew `+678 ms` (> 500 ms) → DEGRADED (= **no new entries**, spec 01 §9). chrony at the same time: system clock `0.0002 s` fast of NTP. | trader log, `chronyc tracking` |
| E5 | A probe on the server with the same method as `measure_clock_skew_ms` (one `l2Book` request, local mid-RTT minus the book's `time`), 20 samples per coin: **BTC +176 … +831 ms (median +436), ETH +201 … +755 ms (median +443); 17/40 samples > 500 ms**. RTT ≈ 315 ms. The book `time` is the last book update and is never in the future, so the error is one-sided (always reads *ahead*). | probe, 2026-12-08 ~16:50 UTC |

Estimated effect of E5 today: ~40 % of the 10-minute checks fail. Each failure blocks entries until a 60 s retry
passes, so the trader is DEGRADED a few percent of the time at random. That costs paper entries, and so calibration
evidence. A real clock error *behind* the exchange is also masked by ~440 ms.

## 2. Invariants for the fix

| # | Invariant | Test |
|---|---|---|
| H1 | With a correct clock, the skew check gives a false DEGRADED in **< 1 %** of checks on the E5 distribution. | Unit test: fake transport replays the E5 samples. min-of-N stays ≤ 500 ms. |
| H2 | A real skew is still caught: a clock **≥ 500 ms ahead** of the exchange always fails the check, and a measurement that cannot be made still fails closed. | Unit tests: E5 samples shifted +500 ms → fail; transport errors → raises (monitor degrades, as now). |
| H3 | An unwritable data directory stops the trader with a **clear, actionable message** and preflight's REFUSED exit (2), not a traceback. | Unit test: read-only data dir → exit 2, a single CRITICAL line naming the path and the fix. |
| H4 | A failed unit **can reach the phone** via the self-hosted ntfy, with its own write-only token, loopback only. Alerting stays opt-in, and a token or URL is never printed. | Unit tests on `ta_alert.py` (fake HTTP): loopback http + bearer token → POST to topic; non-loopback http still refused; no token → nothing sent. |
| H5 | No change to sizing, risk limits, gates, orders, the live guard or the 500 ms threshold. | Diff limited to the files in §3, plus tests and docs. |

## 3. Proposed fix

**A. Clock skew: min of N samples** (`src/trader/preflight.py::measure_clock_skew_ms`). Take N = 7 `l2Book`
samples about 0.2 s apart, compute the same per-sample skew as now, and return the **minimum**. The lag error is
one-sided, so the minimum is the estimate closest to the true offset. On E5 the minimum of the 40 samples was
+176 ms. If fewer than 4 samples succeed, raise (fail closed, as now). Cost: about 2.5 s per check, inside the
monitor's own async task (not the decision path) and once at preflight. Request weight is about 14 per check
against Hyperliquid's 1200/min per IP. `ClockSkewMonitor` and the 500 ms threshold are unchanged.

**B. Data directory: refuse cleanly** (`src/trader/main.py`). Run the data-dir check before opening the journal. On
`OSError`, log one CRITICAL line, e.g. `data dir /opt/tradingagents/data is not writable (Read-only file system):
on the server set TA_DATA_DIR=/var/lib/tradingagents/data in /etc/tradingagents/trader.env`, then exit 2. Docs:
`.env.example` and deploy README step 3 say that the relative defaults are for the dev PC only. Do not add
`Environment=` defaults to `ta-trader.service`: `EnvironmentFile=` overrides them, so they would not have
prevented E1, and they would hide which file is authoritative.

**C. Failure alerts to the phone** (`deploy/ubuntu/ta_alert.py`, `ops.env.example`, deploy README). New optional
keys `TA_ALERT_TOKEN` (and `TA_ALERT_TOPIC`, default `ta-ops`). When the token is set, post to `TA_NTFY_URL` +
topic with `Authorization: Bearer`, plus `Priority: high` and a title of `<unit> FAILED`. `http://` is allowed only for
a loopback host. `ALERT_WEBHOOK_URL` keeps working unchanged, and if both are set both are sent. Server setup: a new
ntfy user `ta-alert` with `wo` on `ta-ops` only. `ta-alert@.service` gains the same loopback-only
`IPAddressAllow/Deny` as `ta-killbot`, **only if** D3 picks ntfy-only.

## 4. Operator decisions

| # | Question | Recommendation |
|---|---|---|
| D1 | Clock fix: **min of 7 samples** (A), or simply raise the threshold to 1000 ms? | **Min of 7.** A higher threshold weakens real detection and still fails on a slow round trip. |
| D2 | Include C (failure alerts to the phone) in this change? | **Yes.** E3 is why the trader could be down for two days unnoticed. |
| D3 | Should the alert unit be allowed to reach only loopback (ntfy-only), or keep `ALERT_WEBHOOK_URL` to external https webhooks too? | **Keep both, no IP restriction.** It costs nothing while the external URL is unset, and leaves a route if the box's ntfy is what broke. |

## 5. Out of scope

- A different clock reference (an OS time-sync status check, or WebSocket timestamps): larger, and OS-specific.
- Checking that the trader's `KILL_SWITCH_PATH` equals the killbot's `TA_KILL_SWITCH_PATH`. Preflight already
  refuses an unwritable kill-switch directory, which covered E1 here. Revisit if a mismatch is ever possible with
  both paths writable.
- Any strategy, risk or calibration change.
