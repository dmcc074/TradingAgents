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

The recorder needs no secrets and imports none of the trading stack (this is enforced by a test).
