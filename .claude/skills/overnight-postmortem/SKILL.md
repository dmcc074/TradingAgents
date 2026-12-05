---
name: overnight-postmortem
description: Review completed trading session logs, compute Brier calibration scores by regime, and generate candidate schema/threshold diffs without altering live production configs.
disable-model-invocation: true
---

# Overnight Session Review & Calibration Loop

Analyze the latest paper or live session logs and produce a safe, reviewable candidate update.

## Steps
1. **Ingest Session Logs:** Read trade fills, rejected signals, escalations, and missed opportunities from the session log directory.
2. **Calibration & Edge Analysis:**
   - Compute the **Brier score** (`mean((p_calibrated - outcome)^2)`) overall and segmented by `regime` (`trending`, `mean_reverting`, `high_vol`, `crisis`).
   - Identify false positives where `setup_quality >= 2` and `confidence > 0.80` resulted in negative net PnL after fees and slippage.
   - Check whether the wake-up pre-filter over-triggered during flat markets.
3. **Generate Safe Candidate (`candidates/`):**
   - Write a timestamped post-mortem report to `candidates/YYYY-MM-DD_postmortem.md`.
   - If threshold or prompt adjustments are warranted, write proposed updates to `candidates/YYYY-MM-DD_schema_candidate.json` along with a clear diff against the active schema.

## Safety Constraint
- **Never** overwrite live production schemas, thresholds, or `src/` files directly. All proposals must remain isolated in `candidates/` awaiting operator sign-off.