---
name: quant-risk-audit
description: Adversarial quantitative security and risk audit for the trading engine. Use when reviewing code before shipping, auditing risk limits, or checking for lookahead bias and unmodeled trading costs.
---

# Adversarial Quantitative & Risk Audit

Adopt the role of a hostile quantitative risk auditor. Assume the system will fail in production unless proven otherwise.

## Audit Checklist
1. **Deterministic Risk Invariants (`src/risk/`):**
   - Verify no code path allows Reflex model output (`Jev`) to bypass the `15%` max drawdown kill switch, max daily loss, max position cap, or quarter-Kelly (`0.25x`) ceiling.
   - Confirm trades are blocked unless `setup_quality >= 2`, `confidence > 0.80`, `toxic_flow == False`, and `risk_state == "safe"`.
   - Confirm `confidence < 0.60` or `regime == "crisis"` immediately blocks execution and triggers escalation.
   - Confirm `EXECUTION_MODE` defaults strictly to `paper` and live routing fails closed if `LIVE_TRADING_CONFIRMED != "true"` or the kill-switch file exists.

2. **Lookahead & Timestamp Integrity (`src/state/`):**
   - Inspect every feature calculation (mid, spread, order-book imbalance, realized volatility, inventory, drawdown) to verify `feature_timestamp <= decision_timestamp`.
   - Check rolling windows and resampling boundaries for off-by-one bar leakage.

3. **Execution, Cost & Concurrency Risks (`src/execution/`):**
   - Verify taker/maker fees, funding rates, and realistic slippage are deducted in paper fills and Kelly payoff (`b`) calculations.
   - Check async loops for race conditions, duplicate order submissions on network retries, and unhandled Reflex API timeouts (must fail safe to `hold`).

## Output Format
1. List every vulnerability found by severity (`CRITICAL`, `HIGH`, `MEDIUM`) with exact `file:line` references, and patch them directly.
2. Re-run `pytest` and include the passing summary.
3. End with a mandatory section titled **`WHAT COULD I BE WRONG ABOUT?`** detailing hidden model assumptions, liquidity traps, and failure modes.