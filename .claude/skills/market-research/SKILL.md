---
name: market-research
description: Analyze the current crypto market regime and research 5 to 10 asymmetric token setups with supply, unlock, revenue, bear case, and invalidation analysis. Use when researching market conditions or generating trading theses.
context: fork
---

# Crypto Market Regime & Asymmetric Thesis Research

Execute deep fundamental and market-structure research without modifying any application code in `src/` or `tests/`.

## Workflow
1. **Macro & Market Regime (`research/00_market_regime.md`):**
   - Gather live data with dates and primary sources for BTC and ETH trend structure, BTC dominance, total stablecoin supply/flows, perpetual funding rates, open interest, macro liquidity conditions, and active narrative rotation.
   - Classify the current regime as one of: `trending`, `mean_reverting`, `high_vol`, or `crisis`.

2. **Asymmetric Setups (`research/finalists/<ticker>.md`):**
   - Identify 5 to 10 assets where market valuation is disconnected from fundamentals, adoption, or upcoming catalysts.
   - For each finalist, write a standalone markdown file containing:
     - **Tokenomics & Value Accrual:** Circulating vs. FDV supply, upcoming unlock cliffs, protocol fees, protocol revenue, TVL, active users, top holder concentration, and explicit mechanics of how (or whether) value accrues to the token.
     - **Catalysts vs. Speculation:** Separate confirmed, dated catalysts from unconfirmed rumors/speculation.
     - **Aggressive Bear Case:** Build the strongest possible counter-thesis (competition, dilution, incentive decay, regulatory or technical risk).
     - **Hard Invalidation:** Exact price levels, on-chain metric drops, or event failures that falsify the thesis.
     - **Reflex Schema Seed:** Recommended regime filter, expected payoff asymmetry (`b`), and invalidation stop level.

## Strict Rules
- Cite primary sources (DefiLlama, TokenUnlocks, Coinglass, official governance/docs) with dates for every figure.
- Never invent or extrapolate metrics. Mark unavailable data explicitly as `[UNVERIFIED]`.