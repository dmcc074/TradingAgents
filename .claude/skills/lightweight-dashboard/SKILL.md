---
name: lightweight-dashboard
description: Build and maintain an ultra-low-compute, read-only web dashboard for monitoring trading PnL, drawdown tiers, recent trades, and system health on a resource-constrained Ubuntu server.
---

# Ultra-Low-Compute Trading Dashboard Standards

Enforce strict resource efficiency and read-only safety when building `src/dashboard/` and `deploy/dashboard.service`.

## Hard Compute & Architecture Constraints
1. **Zero Node.js / Zero Build Step:** Do NOT introduce `npm`, React, Vite, Tailwind CLI, Streamlit, Dash, or Plotly. Serve a single self-contained `src/dashboard/static/index.html` using vanilla JavaScript, light + dark themes (OS default, toggle remembered in localStorage), and inline SVG charts rendered client-side in the user's browser.
2. **Minimal Python Backend:** Use a single-worker `FastAPI` + `uvicorn` (or Python stdlib `http.server`) process with no heavy dependencies (`pandas` and `matplotlib` are banned in `src/dashboard/`).
3. **Strict Read-Only Isolation:** Open SQLite databases exclusively in read-only URI mode (`sqlite3.connect("file:...?mode=ro", uri=True)`) and read JSONL logs without locking. Never import or invoke order execution modules (`src/execution/`) from the dashboard.
4. **Zero Idle CPU:** Poll `/api/state` every 5 seconds only when `document.visibilityState === "visible"`. Immediately pause polling when the tab is backgrounded.
5. **Network & Systemd Containment:**
   - Bind strictly to `127.0.0.1` (default port `8080`)—never `0.0.0.0`.
   - Include `deploy/dashboard.service` with `MemoryMax=64M`, `CPUQuota=10%`, and `Restart=on-failure`.

## Required Dashboard Panels
- **System & Risk Header:** Mode badge (`PAPER` vs. `LIVE`), active market regime (`crisis`, `trending`, `mean_reverting`, `high_vol`), kill-switch status, and recorder/trader heartbeat timestamps.
- **PnL & Tiered Risk Ladder:** Net cumulative PnL ($ and %), today's PnL vs. `3%` daily loss limit, current drawdown % with visual thresholds at `5%` (size halved), `10%` (reduce-only), and `15%` (hard halt), win rate, profit factor, and latest Brier calibration score.
- **Client-Side SVG Equity & Drawdown Curve:** Rendered cleanly in browser JS from trade/equity history.
- **Reflex (Jev) Telemetry:** Wake-up filter pass rate, 5-call ensemble disagreement rate, and recent escalation events.
- **Reason Log & Agent Rail:** One card per pipeline stage (recorder, wake filter, Jev, risk gates, sizer, executor, journal, equity, operator) and a 24 h activity feed from `reader.py` (`activity` + `pipeline`) in which every row states its reason (gate code + detail, skip runs, entry size, exit P&L). Motion only on new events, paused when hidden, off under `prefers-reduced-motion`.
- **Recent Trades & Open Positions Table:** Timestamp, pair (`BTC`/`ETH`), side, entry price, code-enforced SL and TP levels, fee/slippage cost, net PnL, `setup_quality`, and consensus `confidence`.