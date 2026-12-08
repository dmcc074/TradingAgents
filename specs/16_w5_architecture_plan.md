# 16 — W5 Operator Ops: Architecture + Implementation Plan (Phases 2–3 combined)

Status: **APPROVED at Gate 2/3 (2026-12-07).** Renumbered 10 → 16 (2026-12-08): main has 10_r1. Spec: `specs/09_w5_operator_ops.md` (approved 2026-12-07, D1–D4).
Phases 2 and 3 are combined because the work is small (two scripts, one pure function, unit files) and the
architecture is mostly placement. Approval of this document covers both gates.
Branch `w5/operator-ops`. Test-first per task (RED through `tests.conftest.impl` or a missing file, then green),
one commit per task. Run commands with `uv run --system-certs`.

## 1. Architecture

### 1.1 Placement

| Piece | File | Runtime | Why there |
|---|---|---|---|
| Kill listener | `deploy/ubuntu/ta_killbot.py` | `/usr/bin/python3`, stdlib only | I9: must work when the venv is broken. It sits beside `ta_alert.py`, `ta_backup.py` and `ta_retention.py`, which follow the same rule. |
| Daily digest | `src/ops/digest.py` (new package `src/ops/`) | project venv | Reuses `src.dashboard.reader` (read-only) and `src.review.brier`. |
| ECE | `src/review/brier.py` → `ece(p, y, n_bins=10)` | pure | Beside `reliability_bins`, which it reuses. |
| ntfy server config | `deploy/ubuntu/ntfy-server.yml` | template, copied to `/etc/ntfy/server.yml` | Tested for its private-only settings (I10). |
| Units | `deploy/ubuntu/ta-killbot.service`, `ta-digest.service`, `ta-digest.timer` | systemd | `ta-nightly.service` gains `OnSuccess=ta-digest.service`. |

Import rules (enforced by AST tests):
- `ta_killbot.py`: **stdlib only**. No `src.*`, no third-party.
- `src/ops/`: may import `src.dashboard.reader`, `src.review.brier` and `src.common.*`. It must **not** import
  `src.execution`, `src.trader`, `src.risk`, `src.reflex`, `src.state`, `src.backtest` or `src.recorder`.
- Nothing in `src/` imports `src.ops` (it is a leaf job).

### 1.2 Kill listener design (`ta_killbot.py`)

Pure core (no I/O, fully unit-tested):
- `Config.from_env(env) -> Config | None`. `None` = unconfigured (no `TA_KILLBOT_TOKEN`): exit 0 (I8). Fields:
  - `url`: `TA_NTFY_URL`, default `http://127.0.0.1:8090`. Only `http://127.0.0.1`, `http://localhost` or
    `https://` are accepted; anything else → exit 2.
  - `token`;
  - `kill_path`: `TA_KILL_SWITCH_PATH`, which must be absolute;
  - `state_path`: `TA_OPS_STATE_DIR` + `/killbot.json`;
  - `max_age_s`: default 600;
  - `cmd_topic` / `ops_topic`: `ta-cmd` / `ta-ops`.
- `parse_line(raw: bytes) -> Msg | None` returns `Msg(id, time, event, topic, text)`. Malformed JSON → `None`
  (logged as "malformed line", no content echoed).
- `decide(msg, now, cfg) -> Action`, one of:
  - `Ignore(reason)`: not `message`, wrong topic, stale (`now − time > max_age_s`), or from the future
    (`time > now + 60`);
  - `Trip(reason_text)`;
  - `Status()`;
  - `Unknown()`.

  Commands: the first word, lower-cased, must be `/kill` or `/status`. The reason is the rest, collapsed to one
  line and cut to 120 chars.
- `trip(path, reason) -> (created: bool, first_line: str)`. One `os.open(O_WRONLY|O_CREAT|O_EXCL, 0o644)`, writes
  `"<iso-utc> phone-kill: <reason>\n"`, then fsync. On `FileExistsError` it reads the first line. Byte-for-byte the
  same format as `KillSwitch.trip(f"phone-kill: {reason}")` (parity test).
- `State` load/save. `{"last_id": str | null, "last_time": int | null}` is written to `<path>.tmp` then
  `os.replace`. A corrupt file is logged and treated as empty, falling back to `since=now−max_age`.

I/O shell (injected for tests: `opener`, `clock`, `sleep`):
- `stream(cfg, since) -> Iterator[bytes]`: `GET {url}/{cmd_topic}/json?since=…` with
  `Authorization: Bearer …`, read timeout 120 s.
- `publish(cfg, title, body, priority, tags)`: `POST {url}/{ops_topic}`.
- `run(cfg, *, opener, clock, sleep) -> int`, the main loop:
  - It saves the state **after** acting on each message, so a crash mid-message replays it. That is harmless:
    a trip is idempotent, and a stale replay is ignored.
  - Backoff 2 → 60 s.
  - HTTP 401/403 → return 2.
  - No successful connection for `TA_NTFY_DOWN_EXIT_S` (default 600) → return 3.
  - HTTP 429 sleeps `Retry-After` (capped at 300 s).
- Logging is to stdout (journald). Error lines name only the exception **type** and the HTTP status; the URL,
  headers and token are never printed (I6).

### 1.3 Digest design (`src/ops/digest.py`)
- `collect(reader_cfg, *, now, candidates_dir) -> DigestInputs`:
  - `DashboardReader(cfg).snapshot()`;
  - ECE from `outcomes` (origin `shadow:jev`, 30 d) via `reader.connect_ro`. This is the one new read-only query,
    with the same window as the snapshot's Brier.
  - whether `candidates/calibration_<yesterday>.json` / `proposal_<yesterday>.json` exist.
- `render(inputs, *, now) -> str`: pure, sections in the order of spec 09 G1, ≤ 3,500 bytes. Over that, the
  pipeline's top reasons are trimmed first, then everything is hard-cut with "…(truncated)". Missing values are
  rendered as `n/a (<why>)`.
- `send(url, token, title, body)`: urllib POST, the same constraints as the listener (loopback http or https only).
- `main(argv, env)`:
  - `--dry-run` prints the digest and sends nothing (operator preview; works with no token);
  - otherwise: no `TA_DIGEST_TOKEN` → exit 0, "not configured";
  - already sent today (`<state dir>/digest.json` holds the UTC date) → exit 0, "already sent";
  - send → write the marker → exit 0;
  - a send failure → exit 1 (OnFailure alert), and no marker is written.
- Configuration reuses `src.dashboard.reader.load_config(env, root)` (`TA_DATA_DIR`, `KILL_SWITCH_PATH`, risk
  limits), so the digest and the dashboard can never disagree on a figure.

### 1.4 Deployment layout (refines spec 09 §3.4)
- **State dir** `/var/lib/tradingagents/ops/` (owner `ta`, created at install) holds `killbot.json` and
  `digest.json`. This replaces the spec's `…/killbot/`, so one small dir serves both jobs.
- **`ops.env` gains:**
  - `TA_NTFY_URL=http://127.0.0.1:8090`
  - `TA_KILLBOT_TOKEN=`
  - `TA_DIGEST_TOKEN=`
  - `TA_KILL_SWITCH_PATH=/var/lib/tradingagents/KILL_SWITCH`
  - `TA_OPS_STATE_DIR=/var/lib/tradingagents/ops`
  - `TA_KILL_MAX_AGE_S=600`

  The listener must **not** load `trader.env`, which holds the Jev API key, so the kill path is duplicated here.
  A test pins it equal to the path in `dashboard.service` and the `ta-trader.service` comment.
- **`ta-killbot.service`:**
  - `Type=simple`, `User=ta`, `ExecStart=/usr/bin/python3 /opt/tradingagents/deploy/ubuntu/ta_killbot.py`;
  - `EnvironmentFile=-/etc/tradingagents/ops.env`;
  - `Restart=on-failure`, `RestartSec=30`, `OnFailure=ta-alert@%n.service`;
  - `ProtectSystem=strict`, `ProtectHome=true`, `PrivateTmp=true`, `NoNewPrivileges=true`;
  - `ReadWritePaths=/var/lib/tradingagents`, `InaccessiblePaths=/var/lib/tradingagents/data`;
  - `RestrictAddressFamilies=AF_INET AF_INET6`, `IPAddressAllow=localhost`, `IPAddressDeny=any`;
  - `After=ntfy.service network-online.target`.
- **`ta-digest.service`:**
  - `Type=oneshot`, `User=ta`, venv python `-m src.ops.digest`;
  - `Environment=TA_DATA_DIR=/var/lib/tradingagents/data` and `KILL_SWITCH_PATH=…`, plus ops.env;
  - `ReadOnlyPaths=/var/lib/tradingagents`, `ReadWritePaths=/var/lib/tradingagents/ops`;
  - `ProtectSystem=strict`, `IPAddressAllow=localhost`, `IPAddressDeny=any`;
  - `OnFailure=ta-alert@%n.service`.
- **`ta-digest.timer`:** `OnCalendar=*-*-* 07:00:00 UTC`, `Persistent=true`. With the once-per-day marker, the
  nightly `OnSuccess=` run and the timer never both send.
- **`ntfy-server.yml`:**
  - `base-url: "https://<machine>.<tailnet>.ts.net"` (operator edits it);
  - `listen-http: "127.0.0.1:8090"`, `behind-proxy: true`;
  - `cache-file: "/var/cache/ntfy/cache.db"`, `cache-duration: "12h"`;
  - `auth-file: "/var/lib/ntfy/user.db"`, `auth-default-access: "deny-all"`;
  - `keepalive-interval: "45s"`, `visitor-request-limit-exempt-hosts: "127.0.0.1"`.
- **README "Phone kill + daily digest" section:**
  - ntfy apt install (fingerprint pinned), config copy;
  - users, ACLs and tokens (exact commands from spec 09 §3.1);
  - `tailscale serve --bg http://127.0.0.1:8090` + `status`; **never `funnel`**;
  - Pixel setup;
  - first-run drill with the trader stopped;
  - revocation.

### 1.5 Failure modes

| Failure | Effect | Detection |
|---|---|---|
| ntfy down | No remote kill; the digest fails | Listener exit 3 after 10 min → webhook alert. The digest's `OnFailure` → alert. |
| Token revoked or wrong | Listener exit 2 | Webhook alert. |
| Tailscale down (phone or server) | No remote kill; the listener is unaffected (loopback) | Operator sees the ntfy app disconnected. Fallback: SSH + `touch`. |
| venv broken | Digest fails; the **listener still works** (system Python) | Digest `OnFailure` alert. |
| State file corrupt | Listener re-reads the last `max_age` of commands; a replayed `/kill` is idempotent | Logged. |
| Clock skew | Commands more than 60 s in the future are ignored | Logged. The existing `clock_monitor` covers server time. |

## 2. Implementation plan

### T1 — ECE (`src/review/brier.py`)
- Tests in `tests/unit/review/test_brier.py`:
  - `test_ece_hand_worked`: 4 points in 2 bins → exact value;
  - `test_ece_perfect_and_empty`: perfect calibration → 0; empty input → `ValueError` (same `_check` as the
    others);
  - `test_ece_matches_reliability_bins`: the weighted sum over `reliability_bins`.
- Implement `ece(p, y, n_bins=10) = Σ n_b/N · |mean_p_b − freq_b|`.

### T2 — Listener pure core (`deploy/ubuntu/ta_killbot.py`)
- Tests in `tests/unit/test_ops_killbot.py`, loaded with the existing `_load` pattern:
  - `test_config_unconfigured_and_url_rules`: no token → `None`; `http://example.com` → error; loopback and
    https are OK; a relative kill path is an error.
  - `test_decide_commands`: `/kill`, `/KILL reason`, `/kill  multi\nline` → one-line reason ≤ 120; `/status`;
    `/clear`, `/resume`, `rm -f x`, empty → `Unknown`.
  - `test_decide_ignores`: `open` / `keepalive` events, a wrong topic, stale by 601 s, 61 s in the future.
  - `test_trip_creates_once_and_keeps_first_reason`.
  - `test_trip_format_matches_killswitch`: same `<iso> <reason>` shape as `src.risk.kill_switch.KillSwitch.trip`.
  - `test_state_roundtrip_and_corrupt_file`.
  - `test_killbot_is_stdlib_only_and_never_deletes` (AST):
    - imports ⊂ the stdlib allowlist;
    - no `unlink`, `remove`, `rmdir`, `rename`, `rmtree` or `truncate`;
    - `os.replace` called only inside `State.save`;
    - `open(…, "w"/"a")` only on the state temp file.

### T3 — Listener I/O loop
- Tests use a fake ntfy server: stdlib `ThreadingHTTPServer` on 127.0.0.1 that serves scripted NDJSON for
  `GET /ta-cmd/json`, records `since=` and auth headers, and records `POST /ta-ops`.
  - `test_kill_end_to_end_blocks_g0`: `/kill` streamed → the file exists → an urgent publish with
    "KILL SWITCH TRIPPED". Then `_engine(tmp_path).authorize(...)` from `tests/unit/risk/test_risk_engine.py`
    (kill file at `tmp_path/"KS"`) returns `ReasonCode.G0_KILL_SWITCH`.
  - `test_second_kill_reports_already_tripped`.
  - `test_status_reads_only_the_kill_file` (the data dir is chmod-unreadable / absent).
  - `test_since_resumes_from_persisted_id_after_restart` and `test_reconnect_after_stream_drop_uses_last_id`.
  - `test_401_exits_2`, `test_unreachable_exits_3` (fake clock), `test_429_honours_retry_after` (fake sleep).
  - `test_token_never_logged`: capture stdout/stderr across the 401, unreachable and malformed paths and assert
    the token string is absent.
  - `test_runs_under_isolated_system_python`: subprocess `sys.executable -I ta_killbot.py` with no token →
    exit 0, "not configured".

### T4 — Digest (`src/ops/digest.py`)
- Tests in `tests/unit/test_ops_digest.py`:
  - reuse the dashboard test journal builders: `night` + `populated`-style fixtures from `tests/test_dashboard.py`,
    imported as helpers;
  - `test_render_has_every_section_with_exact_figures`: equity, drawdown tier, W/L, gate pass rate, top reasons,
    Brier, ECE, recorder;
  - `test_render_bounded_and_trimmed` (a long reason list → ≤ 3,500 bytes);
  - `test_empty_journal_renders_na_without_raising`;
  - `test_main_dry_run_sends_nothing`, `test_main_unconfigured_exit_0`, `test_main_sends_once_per_day` (fake
    sender, marker), `test_send_failure_exits_1_without_marker`;
  - `test_ops_import_boundary` (AST, as `test_import_boundaries.py`).

### T5 — Deployment artefacts + docs
- Tests in `tests/unit/test_ops_scripts.py` (extended):
  - `test_killbot_unit_sandbox`: the exact lines from §1.4; never `EnvironmentFile=…trader.env`; ExecStart
    points at an existing script with `/usr/bin/python3`.
  - `test_digest_unit_and_timer`: oneshot, read-only data, `ReadWritePaths` only the ops dir; timer 07:00 UTC
    `Persistent=true`; `ta-nightly.service` has `OnSuccess=ta-digest.service`.
  - `test_ntfy_config_is_private`: parsed as `key: value` lines (no YAML dependency); listen-http host is
    `127.0.0.1`; `auth-default-access` is `deny-all`; `behind-proxy` is `true`; `cache-file` is set.
  - `test_kill_switch_path_is_consistent`: ops.env.example = dashboard.service = the ta-trader.service comment.
  - `test_readme_never_enables_funnel`: `tailscale funnel` appears only in a "never" sentence.
  - Extend `test_units_wire_alerts_and_point_at_real_scripts` to cover the two new units.
- Write the units, `ntfy-server.yml`, the `ops.env.example` keys, and the README section (spec 09 §3.4 steps,
  revocation, the first-run drill with the trader **stopped**).

### T6 — Full suite, adversarial review (Phase 5), then Phase 6 manual drill
- `pytest` (all), then a code review of the branch. Fix findings, re-run.
- Phase 6 operator steps:
  - install ntfy + `tailscale serve`, create the users and tokens, set up the Pixel;
  - drill: stop `ta-trader`, send `/kill` from the phone, confirm the file and the confirmation notification
    (screen off), send `/status`, remove the file, then revoke the `phone` user and confirm `/kill` gets a 401;
    restart `ta-trader` only after the file is gone.

## 3. Estimate
About 450 lines (listener ~220, digest ~150, ECE ~10, units + config ~60) and ~600 lines of tests. No change to
the trader, risk engine, reflex or dashboard behaviour.
