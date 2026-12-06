# Ubuntu deployment (24/7 target)

Paper only. Live is unreachable in this build (no live venue adapter; `live_guard` always refuses).

1. Create the user and directories:
   `sudo useradd --system --home /opt/tradingagents ta && sudo mkdir -p /var/lib/tradingagents /etc/tradingagents`
2. Install the code at `/opt/tradingagents`, then run `uv sync --frozen` there. Normal CA verification is used;
   never disable TLS verification.
3. Create `/etc/tradingagents/trader.env` (mode 0600, owner `ta`) from `.env.example`, using absolute
   `TA_DATA_DIR` and `KILL_SWITCH_PATH` under `/var/lib/tradingagents`.
4. Make sure the clock is synchronised: `timedatectl set-ntp true`. Preflight degrades the trader when skew
   exceeds 500 ms.
5. Install and start the units:
   `sudo cp deploy/ubuntu/ta-*.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload`
   `sudo systemctl enable --now ta-recorder ta-trader ta-nightly.timer`
6. Emergency stop: `touch /var/lib/tradingagents/KILL_SWITCH`. The trader flattens and HALTs within about
   1 s and is not auto-restarted (exit 1). Review the cause before removing the file.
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
  status and the last 20 log lines to `ALERT_WEBHOOK_URL` (https only). With no URL set, it sends nothing. That
  covers trader exits 1/2/3 (HALT, REFUSED, live refused), which systemd does not restart. Crashes that systemd
  restarts by itself do not alert, and the recorder (`Restart=always`) alerts only if systemd gives up on it. Watch
  for those with `--status` / the dashboard. Test: `sudo systemctl start ta-alert@ta-nightly.service.service`.
- **Journal backups.** `ta-backup.timer` runs at 01:15 UTC. It makes an online SQLite backup of `journal.sqlite3`
  (safe while the trader writes), checks it with `PRAGMA integrity_check`, and keeps `TA_BACKUP_KEEP` (default 14)
  copies in `/var/lib/tradingagents/backups/`. That is the same disk; copy them off the box for real protection.
  Restore only with the trader stopped.
- **Event retention (opt-in).** `ta-retention.timer` deletes sealed event files older than
  `TA_EVENT_RETENTION_DAYS` (minimum 30). With that setting empty it deletes nothing. Replays and the Gate 4a edge
  report need this history, so enable it only once disk space forces it: preview with
  `sudo -u ta python3 /opt/tradingagents/deploy/ubuntu/ta_retention.py --days 90 --dry-run`, then
  `sudo systemctl enable --now ta-retention.timer`.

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
