# Ubuntu deployment (24/7 target)

Paper only. Live is unreachable in this build (no live venue adapter; `live_guard` always refuses).

1. Create the user and directories:
   `sudo useradd --system --home /opt/tradingagents ta && sudo mkdir -p /var/lib/tradingagents /etc/tradingagents`
2. Install the code at `/opt/tradingagents`, then run `uv sync --frozen` there. Normal CA verification is used;
   never disable TLS verification.
3. Create `/etc/tradingagents/trader.env` (mode 0600, owner `ta`) from `.env.example`, replacing the relative dev defaults with absolute
   `TA_DATA_DIR=/var/lib/tradingagents/data` and `KILL_SWITCH_PATH=/var/lib/tradingagents/KILL_SWITCH`. The relative
   defaults resolve inside `/opt/tradingagents`, which the units see as read-only: the trader then refuses to start
   (exit 2, "data dir ... is not writable"), and a phone `/kill` would write a file the trader never reads.
4. Make sure the clock is synchronised: `timedatectl set-ntp true`. Preflight degrades the trader when skew
   exceeds 500 ms.
5. Install and start the units:
   `sudo cp deploy/ubuntu/ta-*.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload`
   `sudo systemctl enable --now ta-recorder ta-trader ta-nightly.timer`
6. Emergency stop: `touch /var/lib/tradingagents/KILL_SWITCH`. The trader flattens and HALTs within about
   1 s and is not auto-restarted (exit 1). Review the cause before removing the file. From the phone: `/kill`
   (see "Phone kill + daily digest" below).
7. Restarts resume the saved ladder and paper account (`trader_state` in the journal). After a 15 % drawdown HALT,
   or if the trader refuses to start because of its saved state (exit 2), review it and then run it with the
   trader's environment, so it finds the right journal:
   `sudo -u ta bash -c 'set -a; . /etc/tradingagents/trader.env; cd /opt/tradingagents && .venv/bin/python -m src.main --reset-state --confirm'`
   (it archives the old state; the next start is a fresh account).
   Removing the kill-switch file alone does not reset a recorded HALT.

The recorder needs no secrets and imports none of the trading stack (this is enforced by a test).

## Alerts, backups and event retention (ops units)

These need only the system `python3` (stdlib) and read optional settings from `/etc/tradingagents/ops.env`
(template: `deploy/ubuntu/ops.env.example`; mode 0600, owner `ta`, never committed).

    sudo install -m 0600 -o ta -g ta deploy/ubuntu/ops.env.example /etc/tradingagents/ops.env   # then edit it
    sudo cp deploy/ubuntu/ta-alert@.service deploy/ubuntu/ta-backup.* deploy/ubuntu/ta-retention.* /etc/systemd/system/
    sudo cp deploy/ubuntu/ta-{trader,recorder,nightly}.service /etc/systemd/system/    # adds OnFailure= only
    sudo systemctl daemon-reload                     # does NOT restart running services
    sudo systemctl enable --now ta-backup.timer

- **Failure alerts.** `ta-trader`, `ta-recorder`, `ta-nightly`, `ta-backup` and `ta-retention` have
  `OnFailure=ta-alert@%n.service`. When a unit enters the *failed* state, the alert posts the unit name, its exit
  status and the last 20 log lines to `ALERT_WEBHOOK_URL` (https only) and/or, with `TA_ALERT_TOKEN` set, to the
  local ntfy topic `ta-ops` at high priority (recipe below). With neither set, it sends nothing. That
  covers trader exits 1/2/3 (HALT, REFUSED, live refused), which systemd does not restart. Crashes that systemd
  restarts by itself do not alert, and the recorder (`Restart=always`) alerts only if systemd gives up on it. Watch
  for those with `--status` / the dashboard. Test: `sudo systemctl start ta-alert@ta-nightly.service.service`.

  Failure alerts to the phone (specs/18; needs the ntfy server from "Phone kill + daily digest" below). The `ta-alert`
  user's password is never used (it authenticates with its token only): type any long random one at the prompt.
  The third line replaces the empty `TA_ALERT_TOKEN=` from the example and keeps `ops.env` at 0600, owner `ta`; it
  refuses if `ops.env` does not exist yet (create it first with the `install -m 0600` line above).

      sudo ntfy user add ta-alert
      sudo ntfy access ta-alert ta-ops wo             # it may only WRITE the ops topic the phone already reads
      sudo test -f /etc/tradingagents/ops.env && T=$(sudo ntfy token add --label=alert ta-alert | grep -o 'tk_[A-Za-z0-9]*') && sudo sed -i '/^TA_ALERT_TOKEN=/d' /etc/tradingagents/ops.env && echo "TA_ALERT_TOKEN=$T" | sudo tee -a /etc/tradingagents/ops.env >/dev/null; unset T
      sudo systemctl start ta-alert@ta-nightly.service.service    # test: "ta-nightly.service FAILED" on the phone
      journalctl -u 'ta-alert@*' -n 3 --no-pager                  # "ntfy topic ta-ops sent (HTTP 200)"
- **Journal backups.** `ta-backup.timer` runs at 01:15 UTC. It makes an online SQLite backup of `journal.sqlite3`
  (safe while the trader writes), checks it with `PRAGMA integrity_check`, and keeps `TA_BACKUP_KEEP` (default 14)
  copies in `/var/lib/tradingagents/backups/`. That is the same disk; copy them off the box for real protection.
  Restore only with the trader stopped.
- **Event retention (opt-in).** `ta-retention.timer` deletes sealed event files older than
  `TA_EVENT_RETENTION_DAYS` (minimum 30). With that setting empty it deletes nothing. Replays and the Gate 4a edge
  report need this history, so enable it only once disk space forces it: preview with
  `sudo -u ta python3 /opt/tradingagents/deploy/ubuntu/ta_retention.py --days 90 --dry-run`, then
  `sudo systemctl enable --now ta-retention.timer`.

## Phone kill + daily digest (optional; specs/09 W5)

Step-by-step runbook, including the Pixel (Tailscale, ntfy app, KILL/STATUS buttons) and the drill:
**[PHONE_SETUP.md](PHONE_SETUP.md)**. Summary:

Your phone can **stop** trading (`/kill`) and ask whether the switch is armed (`/status`). Each morning it gets a
short digest. It can never clear the switch: clearing stays local (step 6 above). The phone talks to a
self-hosted [ntfy](https://docs.ntfy.sh) server on this machine. ntfy listens on `127.0.0.1` only, and the phone
reaches it through `tailscale serve` (HTTPS, reachable from your tailnet only). Never use `tailscale funnel`, a port
forward or a public proxy for it: the kill path must not be reachable from the internet.

**1. ntfy server** (official apt repo; check the key fingerprint is `55BA 774A 6F5E E674 31E4 B6B7 CFDB 962D 4F1E C4AF`):

    sudo mkdir -p /etc/apt/keyrings
    sudo curl -L -o /etc/apt/keyrings/ntfy.gpg https://archive.ntfy.sh/apt/keyring.gpg
    gpg --show-keys /etc/apt/keyrings/ntfy.gpg                 # compare the fingerprint above
    echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/ntfy.gpg] https://archive.ntfy.sh/apt stable main" | sudo tee /etc/apt/sources.list.d/ntfy.list
    sudo apt update && sudo apt install ntfy
    sudo cp deploy/ubuntu/ntfy-server.yml /etc/ntfy/server.yml   # then set base-url (step 2)
    sudo systemctl enable --now ntfy && sudo systemctl restart ntfy
    ss -ltn | grep 8090                                         # must show 127.0.0.1:8090 only

Check which user the package runs ntfy as (`systemctl show ntfy -p User`). It must be able to write
`/var/cache/ntfy` and `/var/lib/ntfy`. Check `ntfy serve --help` for the default `visitor-message-daily-limit`
(the docs disagree).

**2. Tailscale** (on the server and on the phone): install from https://tailscale.com/download, `sudo tailscale up`,
and in the admin console enable MagicDNS and HTTPS certificates. The machine's `*.ts.net` name is published in
public certificate-transparency logs, so give it a name that reveals nothing. Then:

    sudo tailscale serve --bg http://127.0.0.1:8090    # persists across reboots
    tailscale serve status                              # shows https://<machine>.<tailnet>.ts.net → 127.0.0.1:8090

Put that `https://…ts.net` URL in `base-url` in `/etc/ntfy/server.yml` and restart ntfy.

**3. Users, rights and tokens** (deny-all by default; a token carries its user's full rights, so each job has its
own user):

    sudo ntfy user add phone            # you type a password; the phone logs in with it
    sudo ntfy user add ta-killbot       # passwords for the two service users are never used: they use tokens
    sudo ntfy user add ta-digest
    sudo ntfy access phone ta-cmd rw    # publish commands (rw: the app publishes from a subscribed topic)
    sudo ntfy access phone ta-ops ro    # receive confirmations and the digest
    sudo ntfy access ta-killbot ta-cmd ro
    sudo ntfy access ta-killbot ta-ops wo
    sudo ntfy access ta-digest ta-ops wo
    sudo ntfy token add --label=killbot ta-killbot      # → TA_KILLBOT_TOKEN in /etc/tradingagents/ops.env
    sudo ntfy token add --label=digest ta-digest        # → TA_DIGEST_TOKEN

Reading `ta-cmd` shows the phone only its own commands, so `rw` gives it no extra power. Only `phone` can write
`ta-cmd`. ntfy messages carry no sender identity, so these rights *are* the authentication.

**4. Units:**

    sudo install -d -o ta -g ta /var/lib/tradingagents/ops
    sudo cp deploy/ubuntu/ta-killbot.service deploy/ubuntu/ta-digest.* deploy/ubuntu/ta-nightly.service /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now ta-killbot ta-digest.timer
    journalctl -u ta-killbot -n 5                       # "listening on ta-cmd; kill file …"
    sudo -u ta bash -c 'cd /opt/tradingagents && TA_DATA_DIR=/var/lib/tradingagents/data KILL_SWITCH_PATH=/var/lib/tradingagents/KILL_SWITCH .venv/bin/python -m src.ops.digest --dry-run'

The listener runs on the system `python3` (stdlib only) and works when the venv is broken. It may create a file in
`/var/lib/tradingagents` and talk to localhost, nothing else (systemd sandbox). The digest is sent right after the
nightly review (`OnSuccess=`), or at 07:00 UTC if the review failed, at most once per UTC day. If the listener's
token is rejected (exit 2), ntfy stays unreachable for 10 min (exit 3), or it cannot create the kill file (exit 4),
the unit **stops** and the failure alert fires. Fix the cause, then `sudo systemctl restart ta-killbot`.

**5. Phone** (Android, ntfy app from Play or F-Droid): add the server `https://<machine>.<tailnet>.ts.net` with
the `phone` user and its password, subscribe to `ta-ops`, and turn on *instant delivery*. Send commands with HTTP Shortcuts buttons (PHONE_SETUP.md C3). Self-hosted
servers do not use Firebase, so instant delivery is a foreground service. Exempt the ntfy app from battery
optimisation. Tailscale must be connected on the phone for any of this to work. If it is off, SSH + `touch` is
the fallback.

**6. Drill (do it once, with the trader stopped):** `sudo systemctl stop ta-trader`. From the phone, publish
`/status` to `ta-cmd`, then `/kill drill`. Expect an urgent "KILL SWITCH TRIPPED" with the screen off, and
`/var/lib/tradingagents/KILL_SWITCH` to exist. Then `/status` again. Clear it locally (`rm` the file), and only then
`sudo systemctl start ta-trader`. If the app cannot publish, any HTTP-shortcut app can POST the text to
`https://<machine>.<tailnet>.ts.net/ta-cmd` with the phone's credentials.

**Revoke** a lost phone: `sudo ntfy user del phone` (and remove the device from the tailnet). A `/kill` older than
`TA_KILL_MAX_AGE_S` (10 min) is ignored, so a queued message cannot re-trip the switch after you cleared it.

### Trade alerts (W8)

Every paper entry and exit, and every trading mode change (HALTED, DEGRADED, REDUCE_ONLY, daily pause,
started/resumed), goes to its own topic, `ta-trades` (specs/14). `ta-tradebot` reads the journal **read-only**
through the dashboard's reader and writes only its cursor in `/var/lib/tradingagents/ops`. It is not tied to the
trader: if it or ntfy stops, trading carries on, and the alerts wait in the journal until they can be sent. A first
start sends one "trade alerts on" line and does not replay history. A backlog of more than 10 events arrives as one
summary. Exit P&L is the dashboard's own arithmetic. Every message is labelled PAPER or LIVE from the trader's own
mode record.

    sudo ntfy user add ta-trades                        # token only; its password is never used
    sudo ntfy access ta-trades ta-trades wo             # it may only WRITE its topic
    sudo ntfy access phone ta-trades ro                 # the phone only reads it: the topic is output only
    sudo ntfy token add --label=trades ta-trades        # → TA_TRADES_TOKEN in /etc/tradingagents/ops.env
    sudoedit /etc/tradingagents/ops.env                 # add TA_TRADES_TOKEN (see ops.env.example for the other keys)
    sudo cp deploy/ubuntu/ta-tradebot.service /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now ta-tradebot
    journalctl -u ta-tradebot -n 5 --no-pager           # "watching http://127.0.0.1:8090/ta-trades every 5s …"

On the phone, subscribe to `ta-trades` (PHONE_SETUP.md C4). If the unit stops with exit 2 (bad config, token
rejected, or it cannot write its cursor) the failure alert fires. Fix the cause, then
`sudo systemctl restart ta-tradebot`. To pause trade alerts without touching anything else:
`sudo systemctl stop ta-tradebot`. On restart it sends what it missed, or a summary.

## Monitoring dashboard (optional, read-only)

`deploy/dashboard.service` serves a read-only dashboard on `127.0.0.1:8080` (capped at `MemoryMax=64M`,
`CPUQuota=10%`; the data directory is mounted read-only for it, and it reads no secrets).

    sudo cp deploy/dashboard.service /etc/systemd/system/ta-dashboard.service
    sudo systemctl daemon-reload && sudo systemctl enable --now ta-dashboard

It binds loopback only and has no authentication; view it from your PC through an SSH tunnel:
`ssh -L 8080:127.0.0.1:8080 <server>`, then open http://127.0.0.1:8080. Optional overrides
(`DASHBOARD_PORT`, `TA_COST_PROFILE`) go in `/etc/tradingagents/dashboard.env`.
If 8080 is taken on the server (e.g. by qBittorrent), copy `deploy/dashboard.env.example` there to use
`DASHBOARD_PORT=18080`, and tunnel with `LocalForward 18080 127.0.0.1:18080`. See the root `README.md` §9 for the
full 24/7 soak and incident runbook.
