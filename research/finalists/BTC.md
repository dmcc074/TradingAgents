# BTC — Bitcoin (5m Reflex engine finalist)

> **Scope:** this is a Phase 4a test target for the autonomous 5m engine (spec §4.1 universe: BTC, ETH). It is **not live config**. Section 6 is a proposal for `candidates/`, and it goes live only after regression tests pass and the operator approves.
> **Current state:** regime is **`crisis`** (see `../00_market_regime.md`). Gate G3 blocks every entry until the regime exits `crisis`.

**Snapshot:** 2026-12-05 03:01 UTC (Kraken public API). Binance figures come from the regime report pull (02:29–02:34 UTC).

---

## 1. Market structure

| Metric | Value | Source |
|---|---|---|
| Kraken BTC/USD mid | 44,015.2 | Kraken `/Depth`, 03:01 UTC |
| Last closed daily candle (2026-12-04) | O 52,760.7 · H 53,518.3 · L **42,500.0** · C 45,432.7 | Kraken `/OHLC` 1440 |
| 2026-12-03 daily | L 50,731.9 · C 52,760.7 (Binance close **52,853**) | Kraken `/OHLC`; Binance (regime report §9) |
| SMA20 / SMA50 / SMA200 (daily closes) | 59,858 / 70,602 / 71,026 | Kraken `/OHLC` 1440 (derived) |
| Capitulation low | **42,000.00** Binance / 42,500.0 Kraken (2026-12-04) | regime report §2; Kraken |
| Prior range | 59–61k (2026-11-22 → 12-02) | regime report §2 |
| Realized vol 30d / 90d | 69.2% / 52.5% | Binance (regime report §2) |
| Funding (Binance, 30d mean / last, per 8h) | 0.0049% / 0.0013% | regime report §5 |
| OI in coins (Binance, 11-06 → 12-05) | 94.2k → 116.5k (**+23.7%**) | regime report §5 |
| Liquidations, ETF flows | `[UNVERIFIED - REQUIRES LIVE FEED]` | — |

**5m ATR14 distribution (Kraken BTC/USD, 720 bars, 2026-12-02 15:00 → 12-05 02:55 UTC):** p10 **17.6 bp** · median **61.1 bp** · p90 **105.3 bp** · last **121.6 bp**.
⚠ The whole window is the crash. **ATR in a normal regime is `[UNVERIFIED]`.** Kraken's OHLC endpoint returns only 720 bars, so Phase 4a must measure the ATR distribution over ≥ 1 year of 5m history. The p10 value is the closest proxy for quiet conditions.

**Spot book (Kraken, 03:01 UTC, single snapshot):** BTC/USD spread **2.73 bp** (passes G13). L5 depth: bid $93.8k, **ask $0.3k** (a temporarily empty ask side during the crash). BTC/GBP spread **15.27 bp** (fails G13). 24h volume: BTC/USD $1.17B, BTC/GBP $17.9M.

## 2. Catalysts: confirmed vs speculation

**Confirmed / dated**
- FOMC on 2026-12-08/09. The dates are reported by press and **not yet confirmed on the Fed calendar** (regime report §7). The last two decisions were hawkish: +25bp in September, and an October hold with two dissents for a hike (Fed statements 2026-09-16, 2026-10-28).
- Stablecoin supply contraction of **−$13.24B over 30d** (DefiLlama; regime report §4).

**Speculation / unconfirmed**
- The selloff driver is reported as **quantum-computing fear** about legacy BTC outputs. All sources checked say there is **no evidence the cryptography is broken**. Narrative fade versus persistence is unknowable.
- A short squeeze. OI in coins rose while funding stayed flat, so positioning is short-leaning. That is fuel, not a trigger.
- BTC is reported below its realized price of ~$52.5–52.9k (secondary source; the model was not verified).

## 3. Aggressive bear case

**Market**
1. **The quantum narrative is structural, not transient.** If credible research or a migration debate (e.g. freezing legacy P2PK outputs) gains traction, BTC gets a persistent risk premium against ETH. ETH/BTC is already +14.1% over 7d.
2. **Liquidity drain continues.** Stablecoins are net-redeeming, DeFi TVL is −31.6% over 30d, and the Fed is hawkish into FOMC. Capitulation lows often get retested.
3. **Short OI is not exhausted.** Funding has not flipped deeply negative, so there is no clean capitulation signal yet.

**Engine** (the bigger risk for this file)
4. **There may be no 5m edge net of spot costs.** At Kraken Tier 1 spot fees, `b < 1` in every volatility state below ATR ≈ 107 bp (§4). Below that, a coin-flip model loses by construction, and the spec's `p_cal ≥ p_be + 0.03` gate will rarely pass. In quiet regimes the strategy may effectively only work on perps, which a UK retail account cannot use.
5. **Calibration has only crisis data.** If early paper data are collected in this regime, `p_cal` will be fitted on crash dynamics.

## 4. Payoff ratio `b` (spec §2.3–2.4 formula, computed from verified fees)

Bracket: `s = 1.5 × ATR14(5m)`, clipped to [25, 250] bp; `t = 2s`; `b = (t − c)/(s + c)`; `p_be = 1/(1 + b)`.
**These are cost-adjusted payoff ratios, not calibrated probabilities.** `p_cal` does not exist until ≥ 300 resolved paper samples (spec §2.4 cold start).

Round-trip cost `c` = 2 × fee + 2 × slippage. Slippage is the measured half-spread (1.37 bp) for taker profiles and 0 for maker. Funding over H = 1h is ≈ 0 at current rates and is omitted.

| Profile | Fees (per side) | `c` | b @ ATR p10 17.6 | b @ median 61.1 | b @ p90 105.3 | b @ last 121.6 | ATR needed for b = 1 |
|---|---|---|---|---|---|---|---|
| `uk_spot_maker` (Kraken T1) | 0.40% | 80.0 bp | −0.26 | 0.60 (p_be 0.62) | 0.99 | 1.09 | **106.7 bp** |
| `uk_spot_taker` (Kraken T1) | 0.80% | 162.7 bp | −0.58 | 0.08 | 0.48 | 0.59 | **never** (0.82 at the s cap) |
| `perp_taker` (Kraken Futures T1) | 0.05% | 12.7 bp | 1.02 | **1.63** (p_be 0.38) | 1.78 | 1.80 | **16.9 bp** |
| sensitivity: spot maker at T3 ($10K+ 30d volume) | 0.22% | 44.0 bp | 0.13 | 1.03 | 1.35 | 1.42 | 58.7 bp |
| sensitivity: spot taker at T3 | 0.38% | 78.7 bp | −0.25 | 0.61 | 1.00 | 1.10 | 104.9 bp |

Fee sources (fetched 2026-12-05):
- Kraken Pro UK fee page: https://www.kraken.com/en-gb/pro/fees (spot T1 0.40/0.80%, T2 0.30/0.60%, T3 0.22/0.38%; futures T1 0.02/0.05%).
- Kraken blog post of 2026-07-09: https://blog.kraken.com/product/pro/new-kraken-pro-fee-tiers
- Hyperliquid base tier, 0.015/0.045%: https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees. That gives `c` ≈ 11.7 bp, close to the Kraken Futures row.

**Caveat on `uk_spot_maker`:** the protective stop exits as a taker. A realistic maker profile is a maker entry plus a taker exit at SL (`c` ≈ 120 bp at T1), so this row is a **best case**. Phase 2 must define the profile precisely in `config/cost_scenarios.toml`.

## 5. Invalidation levels

**Market structure** (research context; the engine itself uses the per-trade bracket)
- **Crisis extends:** a daily close **below 42,000** (Binance capitulation low; 42,500 on Kraken). The capitulation low is lost, and §9 exit criteria cannot start counting.
- **Crisis-exit price leg:** a daily close **above 52,853** (the 2026-12-03 breakdown close; regime report §9 criterion 4). The other four §9 criteria must also hold.
- **Trend repair** (not required for the engine): reclaim the prior 59–61k range and SMA20 (~59.9k).

**Engine thesis kill criteria for Phase 4a** (Brain proposal)
- A cost profile is **rejected for live** if its net expectancy per trade is ≤ 0 after ≥ 300 resolved samples (spec §2.4 cold-start n), with costs as defined in §4.
- The Jev arm is rejected outright if its net expectancy is ≤ 0 under `perp_taker`. That is the cheapest profile, so if edge fails there, spot cannot rescue it.
- Calibration fails if the Brier score of `p_cal` is not better than a constant predictor at the pessimistic prior `p0 = 0.45` (spec §2.4) on held-out data.

## 6. Reflex schema parameter block (proposal → `candidates/`, NOT live)

Every value either quotes the spec as-is, labelled `[spec]`, or is a Brain proposal, labelled `[proposal]`. Spec values are listed for traceability and are not changed here.

```toml
# candidates/research/btc_params.toml  (proposal; not loaded by runtime)
[symbol]
id = "BTC"                     # envelope only; never sent to the model [spec §4.1]
reference_book = "BTC/USD"     # [proposal] USD-quoted; the GBP book fails G13 (15.3 bp at snapshot)

[cadence]
decision_clock = "5m"          # [spec §2.2]
snapshot_token_budget = 360    # [spec §4.1 rev 2]
ensemble_k = 5                 # [spec §3 rev 2]

[bracket]                      # [spec §2.3]
stop_atr_mult = 1.5
stop_clip_bp = [25, 250]
tp_mult_of_stop = 2.0
time_stop_bars = 12

[gates]                        # [spec §5.2], restated
block_regimes = ["crisis"]     # G3 (escalation); currently ACTIVE
confidence_min_exclusive = 0.80  # G5
setup_quality_min = 2          # G6
toxic_flow_allowed = false     # G7
risk_state_required = "safe"   # G8
calib_edge_buffer = 0.03       # G11: p_cal >= p_be + 0.03
max_spread_bp = 3.0            # G13
min_l5_depth_mult = 5.0        # G13

[phase4a]
cost_profiles = ["uk_spot_maker", "uk_spot_taker", "perp_taker"]   # [spec §2.1]
long_only_for_spot_profiles = true   # [spec §2.1] a model 'short' means flat on spot
min_resolved_samples = 300           # [spec §2.4]
# [proposal] Pre-filter for spot profiles: skip the call when ATR14(5m) is below
# the b = 1 threshold for the active profile (maker T1 ~107 bp, taker T1: never).
# Saves Jev calls on bars that cannot pass G11. Evaluate the arm in Phase 4a; do not assume it.
atr_floor_bp = { uk_spot_maker = 106.7, uk_spot_taker = "disabled", perp_taker = 16.9 }
```

## Sources
- Kraken public API: `/0/public/AssetPairs`, `/Depth`, `/Ticker`, `/OHLC` (interval 5 and 1440). Fetched 2026-12-05 02:40–03:01 UTC.
- Fees: [Kraken Pro fees (UK)](https://www.kraken.com/en-gb/pro/fees); [Kraken blog, new fee tiers (2026-07-09)](https://blog.kraken.com/product/pro/new-kraken-pro-fee-tiers); [Hyperliquid fees](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees). Fetched 2026-12-05.
- Binance, Deribit, DefiLlama, CoinGecko, alternative.me and Fed figures: see `../00_market_regime.md` (retrieved 2026-12-05 02:29–02:40 UTC).
- Spec: `specs/01_system_spec.md` §2.1–2.4, §3, §4.1, §5.1–5.2.
