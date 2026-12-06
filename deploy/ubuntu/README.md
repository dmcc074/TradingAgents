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
