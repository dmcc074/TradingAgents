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

---

# Phases 2–3: Architecture + Implementation Plan (combined; APPROVED at Gate 2/3, 2026-12-08)

## 6. Phase 2 findings (2026-12-08)

- `measure_clock_skew_ms` has two callers, preflight and `ClockSkewMonitor` (through `main.py`), and no direct
  test. Its signature `() -> Awaitable[float]` is all the monitor needs, so the monitor and its tests are unchanged.
- The monitor runs as its own asyncio task (`main.py`, `clock_mon.run`), so a slower measurement never delays a
  decision.
- Preflight already turns a data-dir `OSError` into a critical failure (exit 2). The crash in E2 happens only
  because `run_trader` calls `data.mkdir()` earlier, before the journal opens. An existing but read-only directory
  passes `mkdir(exist_ok=True)` and would fail later in SQLite, so the check must also test writability.
- `ta_alert.py` runs on the system `python3` from `deploy/ubuntu/` and **cannot import `src/`**: the venv may be
  what broke. `ta_killbot.py` already carries its own stdlib loopback-ntfy helper (no proxies, no redirects, Bearer
  only, https or loopback-http only) for the same reason. The alerter copies that pattern rather than sharing it.
- `TA_NTFY_URL` is already an `ops.env` key (killbot, digest, tradebot), so the alerter reuses it. The phone already
  reads `ta-ops`.
- The dev PC is Windows: `os.access` ignores read-only *directories* there. Tests simulate `EROFS` by monkeypatching,
  not with real permissions.

## 7. Design

**A. `src/trader/preflight.py`**

```python
SKEW_SAMPLES = 7        # D1
SKEW_MIN_OK = 4         # fewer successful samples → raise (fail closed)
SKEW_GAP_S = 0.5        # spacing; wider than the 0.2 s in §3 so samples see different book updates

async def measure_clock_skew_ms(info_url=INFO_URL, coin="BTC", *, samples=SKEW_SAMPLES, min_ok=SKEW_MIN_OK,
                                gap_s=SKEW_GAP_S, post=None, now=time.time, sleep=asyncio.sleep) -> float:
    """min over samples of (local mid-RTT − l2Book time). One AsyncClient reused; post/now/sleep injectable."""

def data_dir_problem(path: Path) -> str | None:
    """None if path exists (created if needed) and is writable; else one actionable sentence."""
```

- A per-sample failure (HTTP error, missing or non-numeric `time`) is counted, not raised. If fewer than `min_ok`
  samples succeed, it raises `RuntimeError("clock skew: only k/N samples ...")`. Both callers already treat any
  exception as "unknown → DEGRADED".
- Preflight's message becomes `local - exchange = +NNN ms (min of k samples)`.
- The preflight `data_dir` check calls `data_dir_problem` and keeps the existing OneDrive warning.
- Cost per check: about 7 × (0.32 s RTT + 0.5 s) ≈ 6 s, off the decision path. Startup is about 6 s slower.
  Request weight is 14 per check.

**B. `src/trader/main.py`.** Replace the bare `data.mkdir()` with `data_dir_problem(data)`. If it returns a
problem, log it as `CRITICAL` and return 2, before the journal opens. Message:
`refusing to start: data dir <path> is not writable (<error>). On the server set TA_DATA_DIR=/var/lib/tradingagents/data in /etc/tradingagents/trader.env.`

**C. `deploy/ubuntu/ta_alert.py`** (stdlib only)

- New `ops.env` keys: `TA_ALERT_TOKEN` (empty = channel off) and `TA_ALERT_TOPIC` (default `ta-ops`, must match
  `[A-Za-z0-9_-]{1,64}`). It reuses `TA_NTFY_URL` (default `http://127.0.0.1:8090`, https or loopback-http only).
- The message is built once and sent to every configured channel: webhook (existing behaviour) and ntfy (new). The
  ntfy POST uses headers `Authorization: Bearer`, `Title: <unit> FAILED` (ASCII), `Priority: high` and
  `Tags: rotating_light`, through a no-proxy, no-redirect opener.
- Exit codes:
  - 0: everything configured was sent, or nothing is configured (opt-in, as now).
  - 1: a send failed.
  - 2: a configured channel is invalid. The other, valid channel is still sent first, so an alert goes out whenever
    one can.
- It never prints the token or the webhook URL. It prints the topic and HTTP status only.
- `ta-alert@.service`: comment update only (D3: no IP restriction).
- `ops.env.example`: the two new keys, empty or defaulted.

**D. Docs.**
- `.env.example`: lines 10–11 get the comment `dev PC only: on the Ubuntu server use absolute paths under /var/lib/tradingagents`.
- deploy README:
  - step 3: say what goes wrong with the relative defaults.
  - Alerts section: an ntfy recipe (`ta-alert` user, `wo` on `ta-ops`, token → `TA_ALERT_TOKEN`) and a test command.

## 8. Tasks (test-first; one commit each)

| # | Task | Tests first (red → green) |
|---|---|---|
| T1 | A: min-of-N skew measure | New `tests/unit/test_clock_skew_measure.py`, all with fake `post`/`now`/`sleep` and no network: **(a)** returns the minimum of 7; **(b)** E5 replay: 10 000 seeded draws of 7 from the 40 E5 samples → false rate (> 500) < 1 % (H1); **(c)** E5 samples + 500 ms → every draw > 500 (H2); **(d)** 3 of 7 succeed → raises; 4 of 7 → returns the min of the 4; **(e)** sleeps between samples, not after the last. |
| T2 | B: data-dir refusal | New `tests/unit/test_data_dir_refusal.py`: `data_dir_problem` → None for a writable tmp dir; a sentence naming the path and `TA_DATA_DIR` when `mkdir` raises `OSError(EROFS)` or `os.access` says not writable (monkeypatched); `run_trader` returns **2** without opening the journal; the preflight `data_dir` check uses the same helper (critical). |
| T3 | C: alerter ntfy channel | Extend `tests/unit/test_ops_scripts.py`: token → one POST to `http://127.0.0.1:8090/ta-ops` with Bearer, `Priority: high` and an ASCII title; `TA_NTFY_URL=http://evil.example` → exit 2, nothing sent to it; a bad topic → exit 2; no token and no webhook → 0, nothing sent (existing test kept); both channels → both sent; ntfy send fails → 1; token and URL never in stdout/stderr (capsys); `ops.env.example` has both keys, empty token. |
| T4 | D: docs | `test_ops_scripts`: the deploy README documents `TA_ALERT_TOKEN` and `ntfy access ta-alert ta-ops wo`; `.env.example` carries the dev-only note. |

Then the full `pytest` suite, Phase 5 review (code-reviewer), and a PR.

## 9. Files touched

`src/trader/preflight.py`, `src/trader/main.py`, `deploy/ubuntu/ta_alert.py`, `deploy/ubuntu/ta-alert@.service`
(comment), `deploy/ubuntu/ops.env.example`, `deploy/ubuntu/README.md`, `.env.example`, plus the tests above.
Nothing in `src/risk/`, `src/execution/`, `src/reflex/`, `config/`, or the threshold (H5).

## 10. Rollout (Phase 6, operator)

1. Merge, then on the server: `git pull`, then `sudo systemctl restart ta-trader`. Nothing else needs restarting,
   and no `uv sync` is needed (no dependency change).
2. Alert channel: create the `ta-alert` ntfy user, token and `TA_ALERT_TOKEN`, then send a test alert:
   `sudo systemctl start ta-alert@ta-nightly.service.service`. It should arrive on the phone at high priority.
3. **Acceptance on the real server (H1):** run the new measure 50 times as `ta`. Expect 0–1 results > 500 ms, and
   the trader log shows `min of 7 samples`.

---

# Phase 5: Adversarial review (2026-12-08)

The code-reviewer verdict was "ready after one Important fix". Nothing was Critical. All findings are resolved on
this branch.

| # | Finding | Resolution |
|---|---|---|
| I1 | One reused client means sample 1's round trip includes connection setup. That could bias the minimum, and the E5 probe (a fresh connection per sample) could not show it. | One **unmeasured warm-up** request now goes first. A server probe with connection reuse found no material bias: min-of-7 was +195…+416 ms with or without the warm-up, 0/30 > 500 (§3a). The suggested RTT filter changed nothing there, so it is not added. |
| M1 | No test or doc for a clock behind the exchange. | Test: beyond 500 ms + max(E5) it always fails; 1000 ms behind fails in > 99 % of draws; 600 ms behind can pass. The limit is stated in the `measure_clock_skew` docstring and §3a. |
| M2 | H1 test draws samples independently. | Kept. The on-server acceptance (§10.3) stays mandatory and is the real test. |
| M3 | `run_trader` refusal test did not check that the path is in the message. | Asserted. |
| M4 | ntfy URL check accepted userinfo, query, fragment and path, so an alert could be misdelivered silently. | All refused (exit 2). Tests added. |
| M5 | `MAX_BODY` counts characters; multibyte logs could exceed ntfy's 4096-byte limit. | ntfy body capped at 4000 bytes, cut on a character boundary. |
| M6 | README recipe put a password on the sudo command line, and `tee -a` could create a world-readable `ops.env`. | The password is now typed at the prompt. The recipe refuses without an existing `ops.env`, replaces the key in place, and keeps the file at 0600, owner `ta`. |
| M7 | Preflight said "min of 7" even when fewer samples succeeded. | `measure_clock_skew` returns `SkewMeasurement(skew_ms, used, samples)`; the message is `min of k/7 samples`. |

## 3a. Server measurements behind A (dmccserver; chrony offset under 1 ms throughout)

| Probe | Single samples > 500 ms | min-of-7 (range) | min-of-7 > 500 ms |
|---|---|---|---|
| E5 (new connection per sample, 0.3 s gap) | 17/40 | n/a | n/a |
| Cold connections, 0.5 s gap, 30 checks | 89/210 | +121 … +396 | 0/30 |
| Reused connection, warm-up + 0.5 s gap, 30 checks | 105/210 | +195 … +416 | 0/30 |

Residual masking for a clock behind the exchange is the min-of-7 itself (+121 … +416 ms here). Such a clock is
caught only beyond about 620–920 ms behind. A clock ahead is caught from 500 ms.
