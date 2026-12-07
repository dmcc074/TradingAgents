# 09 — W5 Operator Ops: Trip-Only Phone Kill + Daily Digest (Phase 1: Spec & Tool Verification)

Status: **APPROVED at Gate 1 (2026-12-07)**, with operator decisions D1–D4 recorded in §6. Source:
`specs/04_improvement_plan.md` §1 W5. W5 is independent of the W0 → W4 research line and does not change any
trading behaviour.

## 0. Goal

1. **Stop trading from a phone.** One message from the operator's phone creates the kill-switch file. The trader
   already treats that file as G0: `RiskEngine` reads `KillSwitch.is_tripped()` on every decision →
   `G0_KILL_SWITCH`, and the trader flattens and HALTs (exit 1, no auto-restart).
2. **One morning message.** After the nightly review, push a digest the operator can read in under 10 minutes.

## 1. Non-negotiable invariants

| # | Invariant | How it is enforced and tested |
|---|---|---|
| I1 | The remote channel can **only create** the kill file. It cannot clear it, change config, read secrets, or place orders. | The listener module has no delete/rename/write except one `O_CREAT \| O_EXCL` open of `KILL_SWITCH_PATH` and its own state file (AST test). systemd sandbox: `ProtectSystem=strict`, write access only to `/var/lib/tradingagents`, `InaccessiblePaths=/var/lib/tradingagents/data`. It never imports `src.execution` / `src.trader` / `src.risk` / `src.reflex` (import-boundary test). |
| I2 | Clearing stays **local and manual** (`rm /var/lib/tradingagents/KILL_SWITCH` + restart). | No "resume", "clear" or "unkill" command exists. Any other text is ignored and logged. |
| I3 | A compromised channel can therefore only **stop** trading. | Follows from I1 + I2. Documented as the accepted residual risk (nuisance halt). |
| I4 | A trip is idempotent and keeps the first reason. | Same semantics as `src/risk/kill_switch.py` `KillSwitch.trip` (parity test). |
| I5 | A **queued, old** kill message must not re-trip after the operator cleared the switch. | Messages whose `time` is more than `MAX_AGE` (default 10 min) old are ignored + logged. The last processed message id is persisted and passed as `since=<id>`, so a restart does not replay. |
| I6 | Secrets (ntfy tokens) never appear in logs, messages, the digest, or exceptions. | Tokens live in `/etc/tradingagents/ops.env` (0600, owner `ta`). Errors are logged as exception **type** only (as `ta_alert.py` does). Test: the token string never appears in captured output. |
| I7 | TLS verification is never disabled. | The phone reaches ntfy over HTTPS (`tailscale serve`, Let's Encrypt certificate). Server-side clients talk to `127.0.0.1` over plain HTTP: loopback only, never across a network. |
| I8 | Everything is **opt-in**: with no token configured, nothing listens and nothing is sent. | The unit exits 0 with a log line when unconfigured (same pattern as `ta_alert.py`). |
| I9 | The kill path must work when the project venv is broken. | The listener is **stdlib only**, run by `/usr/bin/python3` (same reason `ta-alert@` uses system Python). |
| I10 | The ntfy server is **never reachable from the internet**. | ntfy binds `127.0.0.1:8090` only. The only remote path is `tailscale serve` (tailnet-only). `tailscale funnel` is never used. A unit/config test asserts both. |

## 2. Tool verification (fetched 2026-12-07)

Sources: docs.ntfy.sh (install, config, publish, subscribe/api, subscribe/phone, releases), ntfy.sh/#pricing,
tailscale.com KB 1312 (serve), the Tailscale CLI serve reference, KB 1153 (HTTPS), KB 1081 (MagicDNS), and KB 1031
(Linux install). Telegram (core.telegram.org/bots/api) was also verified, then not chosen (D1).

### 2.1 ntfy server (current stable v2.38.3, 2026-11-27; Android app v1.25.2)
- **Install (Ubuntu, official apt repo):**
  - keyring `https://archive.ntfy.sh/apt/keyring.gpg` → `/etc/apt/keyrings/ntfy.gpg`, fingerprint
    `55BA 774A 6F5E E674 31E4 B6B7 CFDB 962D 4F1E C4AF`;
  - repo line `deb [arch=amd64 signed-by=/etc/apt/keyrings/ntfy.gpg] https://archive.ntfy.sh/apt stable main`;
  - `apt install ntfy`, unit `ntfy.service`, config `/etc/ntfy/server.yml`.
  - The deb package's service user is **not verified**; check at install time.
- **Private config keys:** `base-url`, `listen-http: "127.0.0.1:8090"` (format `[host]:port`), `behind-proxy: true`,
  `cache-file` (SQLite, so the cache survives restarts), `cache-duration` (default 12h), `auth-file`,
  `auth-default-access: deny-all`, `keepalive-interval` (45s in the example; the Android app times out at 77 s,
  so keep it below that).
- **Users / ACL:** `ntfy user add <u>`, `ntfy access <u> <topic> <perm>` with perm `read-write|rw`,
  `read-only|ro`, `write-only|wo`, `deny|none`. `ntfy token add [--expires=…] [--label=…] <u>`. Tokens look like
  `tk_` + 29 chars (32 total).
  - **Tokens grant the user's full rights** ("granular access tokens are on the roadmap"). So every role gets **its
    own user** with a narrow ACL.
- **Client auth:** `Authorization: Bearer tk_…` (verbatim in the docs) or `Basic`. The `?auth=` query form exists,
  but we always use the header.
- **Messages carry no publisher identity.** The JSON fields are `id, time, expires, event, topic, sequence_id,
  message, title, tags, priority, click, actions, attachment`. Who may post a command is therefore decided
  **only by the ACL** (plus tailnet reachability).
- **Subscribe:** `GET /<topic>/json?since=<message id>` is an NDJSON stream with `open` / `keepalive` / `message`
  events. `since=<id>` replays what was missed while the message is cached (with `cache-file`, this survives
  restarts).
- **Publish:** `POST /<topic>` with a plain-text body. Headers `Title`, `Priority` (1–5 / `urgent`…), `Tags`,
  `Markdown: yes`. A body over 4,096 bytes becomes an attachment, so the digest stays ≤ 3,500 bytes.
- **Rate limits:**
  - visitor bucket 60 requests, refilled one per 5 s; `visitor-request-limit-exempt-hosts` exists.
  - Without `behind-proxy`, every proxied visitor counts as one.
  - The `visitor-message-daily-limit` default is documented inconsistently; **check with `ntfy serve --help`
    at install**.
- **Android:** the app "won't use Firebase for any self-hosted servers". **Instant delivery** is a foreground
  service that delivers "even when your phone is in doze mode". Credentials for a custom server are supported.
  - **Not verified:** the exact add-user dialog, and publishing a message from inside the app. Phase 4 verifies
    both on the phone. Fallback: any HTTP-shortcut app POSTing to `ta-cmd` with the phone token.

### 2.2 Tailscale
- `tailscale serve --bg http://127.0.0.1:8090` proxies HTTPS on the node's
  `<machine>.<tailnet>.ts.net` name to the local service.
  - **tailnet-only** ("Available within your tailnet"); `tailscale funnel` is the public variant and is not used.
  - With `--bg` it "runs persistently" and "automatically resumes" after a reboot or a Tailscale restart.
  - `tailscale serve status`, `tailscale serve reset`.
  - The exact one-line form above is composed from documented syntax; it gets a **smoke test at install**.
- **HTTPS:** enable MagicDNS + HTTPS certificates in the admin console. The Let's Encrypt certificate is renewed by
  Tailscale for serve.
  - **The machine's `.ts.net` name is recorded in the public Certificate Transparency logs.** The machine name must
    not contain anything sensitive.
- Serve strips and sets `Tailscale-User-*` identity headers. We do not rely on them.

### 2.3 Security model (two independent layers for `/kill`)
1. **Reachability:** only devices signed into the operator's tailnet can reach the ntfy server at all.
2. **Authorisation:** ntfy runs deny-all, and **only the `phone` user can write `ta-cmd`**. The listener can only
   read `ta-cmd` and write `ta-ops`. The digest can only write `ta-ops`. No token can do more than its user's ACL.

Residual risks (accepted, documented):
- **Unlocked phone in the wrong hands:** it can trip the switch (I3: it can only stop trading). Revoke with
  `ntfy user del phone` or by removing the device from the tailnet.
- **Tailscale down on the phone or the server:** remote kill is unavailable. The listener itself connects over
  loopback and is unaffected. Fallback: SSH and `touch` the file, as today.
- **ntfy stores messages** in its own cache file (12 h). Digests contain no secrets (I6). That file sits under
  ntfy's own state dir, not the project data dir.

## 3. Functional requirements

### 3.1 Topics and users

| Topic | Direction | `phone` | `ta-killbot` | `ta-digest` |
|---|---|---|---|---|
| `ta-cmd` | phone → server | read-write¹ | read-only | — |
| `ta-ops` | server → phone | read-only | write-only | write-only |

¹ Refined in T5 (was write-only): the Android app publishes from a subscribed topic, which needs read. Reading
`ta-cmd` shows the phone only its own commands, so this adds no power.

All other access is denied (`auth-default-access: deny-all`). No admin user is needed day to day: `ntfy user` /
`ntfy access` run as root on the server against the auth file.

### 3.2 Kill listener (`ta-killbot.service`, stdlib, system Python)
- K1. Stream `GET http://127.0.0.1:8090/ta-cmd/json?since=<last id>` with `Authorization: Bearer <killbot
  token>`. Use a read timeout of 120 s (keepalives every 45 s) and reconnect with exponential backoff 2 s → 60 s.
  Persist the last processed message id to `/var/lib/tradingagents/killbot/state.json` (temp file +
  `os.replace`). On first start there is no id, so use `since=<now − MAX_AGE>`.
- K2. Accept only `event == "message"` on topic `ta-cmd` with `now − time ≤ MAX_AGE`. Everything else is ignored.
  Stale commands are logged.
- K3. Commands (the message text, trimmed, case-insensitive):
  - `/kill [reason]` creates the kill file with `"<ts> phone-kill: <reason ≤ 120 chars>"`. It publishes an
    urgent (`Priority: 5`) "KILL SWITCH TRIPPED at <ts>" to `ta-ops`, or "already tripped since <first line>".
  - `/status` (D2, minimal) publishes the kill-switch state (and the first line of the file if present),
    listener uptime and the last processed command time. It reads **nothing else**: no journal, no config.
  - Anything else publishes "unknown command: only /kill and /status exist" and is logged.
- K4. Errors:
  - HTTP 401/403 (bad or revoked token) → exit 2.
  - ntfy unreachable for more than 10 min → exit 3.
  - The kill file cannot be created → exit 4 (with an urgent "KILL FAILED" message if ntfy is reachable).
  - Exits 2/3/4 **stop** the unit (`RestartPreventExitStatus=2 3 4`), so systemd `OnFailure=` sends the existing
    webhook alert (D4); systemd skips `OnFailure=` while it is auto-restarting a unit (Phase 5 review). The
    operator fixes the cause and restarts it. Unexpected crashes still restart after 30 s.
  - HTTP 429 honours `Retry-After`.
- K5. If publishing the confirmation fails, the trip still stands. The failure is logged; the file is the source
  of truth.

### 3.3 Daily digest (`ta-digest.service`, project venv)
- G1. Plain text, ≤ 3,500 bytes, no secrets. Every figure is read from the journal or the nightly output, never
  invented. Missing data → "n/a (reason)".
  - **Account:** equity, total P&L, today's P&L, drawdown % and ladder tier, kill switch, trader mode, heartbeat age.
  - **Trading (24 h):** trades, W/L, net P&L, fees + slippage.
  - **Pipeline (24 h):** wake checks / wakes, decisions (Jev / fallback), gate pass rate, top three block reasons
    with counts, escalations.
  - **Calibration:** Brier (30 d, n), **ECE** (30 d, 10 bins; new pure `ece()` in `src/review/brier.py`), and
    whether last night wrote a calibration candidate / threshold proposal.
  - **Edge monitor:** "not built (W3)".
  - **Recorder:** health, gaps, reconnects, disk free.
- G2. Source: `src.dashboard.reader.DashboardReader.snapshot()` (read-only; already has every field except ECE)
  plus the nightly result. No duplicated journal queries.
- G3. Transport: `POST http://127.0.0.1:8090/ta-ops` with the digest token, `Title: TradingAgents daily
  <date>`, `Tags`, and default priority. Opt-in (no token → exit 0, nothing sent). A send failure → non-zero exit
  → `OnFailure=` alert.
- G4. Trigger (D3): `ta-nightly` gains `OnSuccess=ta-digest.service`. `ta-digest.timer` at 07:00 UTC is the
  fallback. The digest is sent at most once per UTC day; a marker under `/var/lib/tradingagents/killbot/` records
  the last date sent.

### 3.4 Deployment (documented in `deploy/ubuntu/README.md`; installs are manual, operator-run)
- **ntfy:**
  - apt install as in §2.1;
  - `deploy/ubuntu/ntfy-server.yml` template: 127.0.0.1:8090, behind-proxy, cache-file, auth-file, deny-all,
    `keepalive-interval: 45s`, `visitor-request-limit-exempt-hosts: 127.0.0.1`;
  - user/ACL/token commands from §3.1.
- **Tailscale:** `tailscale serve --bg http://127.0.0.1:8090`, then confirm with `tailscale serve status`.
- **New units:** `ta-killbot.service`, `ta-digest.service`, `ta-digest.timer`; `ta-nightly.service` gets
  `OnSuccess=`. `ta-killbot` and `ta-digest` get `OnFailure=ta-alert@%n.service`.
- **`ta-killbot.service`:**
  - `User=ta`, `/usr/bin/python3`, `Restart=on-failure`, `RestartSec=30`;
  - `ProtectSystem=strict`, `ReadWritePaths=/var/lib/tradingagents`,
    `InaccessiblePaths=/var/lib/tradingagents/data`;
  - `NoNewPrivileges`, `PrivateTmp`, `RestrictAddressFamilies=AF_INET AF_INET6`,
    `IPAddressAllow=localhost`, `IPAddressDeny=any`;
  - `EnvironmentFile=/etc/tradingagents/ops.env`.
- **New `ops.env` keys:** `TA_NTFY_URL=http://127.0.0.1:8090`, `TA_KILLBOT_TOKEN`, `TA_DIGEST_TOKEN`,
  `TA_KILL_MAX_AGE_S=600`.
- **Phone (Pixel):**
  - Install the Tailscale app and the ntfy app.
  - Add server `https://<machine>.<tailnet>.ts.net` with the `phone` user, and subscribe to `ta-ops`.
  - Turn on instant delivery and exempt the ntfy app from battery optimisation.
  - Send `/kill` to `ta-cmd` once, while the trader is **stopped**, to prove the path. Then clear the switch
    locally.

## 4. Test plan (Phase 4, test-first)

Unit tests use a local fake ntfy HTTP server (stdlib `http.server` on 127.0.0.1) that streams NDJSON and records
publishes. There are no real network calls in CI.

- **Kill end to end:** a fresh `/kill` message → the file exists with the reason, and an urgent confirmation was
  published to `ta-ops`. With that file present, `RiskEngine.authorize` returns `G0_KILL_SWITCH` (through the
  real gate).
- **First reason kept:** a second `/kill` → the first reason is kept; the reply says "already tripped".
- **Stale or wrong input:** a stale `time`, a non-`message` event (`open`, `keepalive`), or a different topic → no
  file, no reply. Stale commands are logged.
- **No other commands:** `/clear`, `/resume`, `rm …`, or arbitrary text → no file change, "unknown command" reply.
- **`/status`:** reports state without reading anything but the kill file. A test with an unreadable data dir
  still passes.
- **Restarts and reconnects:** the last id is persisted and used as `since=` after a restart, and a replayed
  message is not double-processed. A reconnect after the stream drops resumes from the last id.
- **Errors:** 401 → exit 2. Unreachable for longer than the limit → exit 3 (clock injected). 429 honours
  `Retry-After`.
- **Secrecy:** no token in stdout/stderr/log on any path.
- **AST checks on the listener:** no `unlink`, `remove`, `rmdir`, or `rename`; `os.replace` only on the state
  file; write-mode opens only for the kill file (`O_EXCL`) and the state temp file.
- **Imports and runtime:** stdlib-only imports. The listener runs under `/usr/bin/python3 -I` with no venv.
- **Digest:**
  - a fixture journal → every section present with exact figures, ≤ 3,500 bytes;
  - empty journal → "n/a (…)" everywhere, no exception;
  - sent at most once per day;
  - `ece()` pinned on a hand-worked example.
- **Config and units:**
  - `ntfy-server.yml` binds `127.0.0.1` only, `auth-default-access: deny-all`, `behind-proxy: true`;
  - the README never mentions `tailscale funnel` except to forbid it;
  - unit sandbox lines as listed in §3.4;
  - no unit has write access to `config/`.
- **Manual (Phase 6, on the phone):**
  - publish `/kill` from the ntfy app (verifies §2.1's unverified item);
  - receive the confirmation with the screen off (doze);
  - `/status` round trip;
  - revoke the `phone` user and confirm `/kill` is rejected (401 in the app).

## 5. Out of scope
- Clearing the kill switch remotely (forbidden by I2).
- Any public endpoint (`tailscale funnel`, port forwarding, ntfy.sh).
- Moving the existing failure alerts (D4: unchanged).
- Edge-decay content beyond "not built" (W3).
- Automating the ntfy/Tailscale install (documented manual steps only).

## 6. Operator decisions (Gate 1, 2026-12-07)
- **D1 Channel:** self-hosted ntfy on the trading server, reachable only via `tailscale serve`. The phone is Android
  (Pixel), so there is no iOS relay through ntfy.sh. Telegram and ntfy.sh were considered and not chosen.
- **D2 `/status`:** yes, minimal: kill-switch state and listener uptime only.
- **D3 Digest time:** right after the nightly review (`OnSuccess=`), with a 07:00 UTC fallback timer.
- **D4 Failure alerts:** keep the current `ALERT_WEBHOOK_URL` path unchanged.
