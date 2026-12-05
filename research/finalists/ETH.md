# ETH — Ether (5m Reflex engine finalist)

> **Scope:** this is a Phase 4a test target for the autonomous 5m engine (spec §4.1 universe: BTC, ETH; one shared, anonymised calibration with BTC). It is **not live config**. Section 6 is a proposal for `candidates/`, and it goes live only after regression tests pass and the operator approves.
> **Current state:** regime is **`crisis`** (see `../00_market_regime.md`). Gate G3 blocks every entry until the regime exits `crisis`.

**Snapshot:** 2026-12-05 03:01 UTC (Kraken public API). Binance figures come from the regime report pull (02:29–02:34 UTC).

---

## 1. Market structure

| Metric | Value | Source |
|---|---|---|
| Kraken ETH/USD mid | 1,388.17 | Kraken `/Depth`, 03:01 UTC |
| Last closed daily candle (2026-12-04) | O 1,611.60 · H 1,624.09 · L **1,317.29** · C 1,411.45 | Kraken `/OHLC` 1440 |
| 2026-12-03 close | 1,611.36 | Kraken `/OHLC` 1440 |
| SMA20 / SMA50 / SMA200 (daily closes) | 1,687.4 / 2,030.4 / 2,085.3 | Kraken `/OHLC` 1440 (derived) |
| Capitulation low | **1,300.00** Binance / 1,317.29 Kraken (2026-12-04). This is the lowest daily low in Kraken's 720-day window; the next lowest is 1,384.17 on 2025-04-09. | regime report §2; Kraken |
| Realized vol 30d / 90d | 66.4% / 54.8% | Binance (regime report §2) |
| ETH/BTC | 0.03167; SMA20 / 50 / 200 at 0.0284 / 0.0287 / 0.0292; **+14.1% over 7d** | Binance (regime report §2) |
| Funding (Binance, 30d mean / last, per 8h) | 0.0034% / 0.0077%; 19 of 90 periods negative | regime report §5 |
| OI in coins (Binance, 11-06 → 12-05) | 2.32M → 2.75M (**+18.4%**) | regime report §5 |
| ETF flows, liquidations, staking flows | `[UNVERIFIED - REQUIRES LIVE FEED]` | — |

**5m ATR14 distribution (Kraken ETH/USD, 720 bars, 2026-12-02 15:00 → 12-05 02:55 UTC):** p10 **19.4 bp** · median **49.8 bp** · p90 **83.3 bp** · last **99.4 bp**.
⚠ The whole window is the crash. **ATR in a normal regime is `[UNVERIFIED]`.** Phase 4a must measure the ATR distribution over ≥ 1 year of 5m history.

**Spot book (Kraken, 03:01 UTC, single snapshot):** ETH/USD spread **2.23 bp** (passes G13). L5 depth: bid $66.7k, ask $8.7k. ETH/GBP spread **15.68 bp** (fails G13). 24h volume: ETH/USD $280.7M, ETH/GBP £3.5M.

## 2. Catalysts: confirmed vs speculation

**Confirmed / dated**
- FOMC on 2026-12-08/09. The dates are reported by press and **not yet confirmed on the Fed calendar**. The Fed has been hawkish (see BTC.md §2 and regime report §7).
- ETH is outperforming BTC through the crash: ETH/BTC is +14.1% over 7d and above its 20/50/200-day SMAs (Binance).

**Speculation / unconfirmed**
- That ETH outperformance reflects a **BTC-specific (quantum) selloff**, not a flight from crypto. This is an inference from price, and it is consistent with press narrative.
- **No ETH-specific dated protocol catalyst** (upgrade or fork) was verified in this pass. Status: `[UNVERIFIED]`.

## 3. Aggressive bear case

**Market**
1. **Relative strength is a squeeze, not a rotation.** ETH/BTC jumped from 0.0279 to 0.0317 in three sessions. If BTC stabilises, the pair can mean-revert, and ETH would then underperform on the way up.
2. **Higher beta to liquidity.** ETH is the DeFi collateral asset. DeFi TVL is −31.6% over 30d and stablecoins are net-redeeming, so a second deleveraging leg hits ETH harder.
3. **The capitulation low is a multi-year low.** 1,300 sits below the April 2025 low (1,384 on Kraken). There is little historical support below it.

**Engine**
4. **There may be no 5m edge net of spot costs.** ETH's median ATR is *lower* than BTC's (49.8 vs 61.1 bp), so `b` on spot profiles is worse than BTC's. Even at the crisis median, spot taker has **b < 0**.
5. **Shared calibration hides ETH-specific miscalibration.** Phase 4a should report Brier scores per symbol, even though the spec pools them.

## 4. Payoff ratio `b` (spec §2.3–2.4 formula, computed from verified fees)

Bracket: `s = 1.5 × ATR14(5m)`, clipped to [25, 250] bp; `t = 2s`; `b = (t − c)/(s + c)`; `p_be = 1/(1 + b)`.
**These are cost-adjusted payoff ratios, not calibrated probabilities.** `p_cal` does not exist until ≥ 300 resolved paper samples.

Round-trip cost `c` = 2 × fee + 2 × slippage. Slippage is the measured half-spread (1.12 bp) for taker profiles and 0 for maker. Funding over 1h is ≈ 0 and is omitted.

| Profile | Fees (per side) | `c` | b @ ATR p10 19.4 | b @ median 49.8 | b @ p90 83.3 | b @ last 99.4 | ATR needed for b = 1 |
|---|---|---|---|---|---|---|---|
| `uk_spot_maker` (Kraken T1) | 0.40% | 80.0 bp | −0.20 | 0.45 (p_be 0.69) | 0.83 | 0.95 | **106.7 bp** |
| `uk_spot_taker` (Kraken T1) | 0.80% | 162.2 bp | −0.54 | −0.05 | 0.31 | 0.44 | **never** (0.82 at the s cap) |
| `perp_taker` (Kraken Futures T1) | 0.05% | 12.2 bp | 1.11 | **1.58** (p_be 0.39) | 1.73 | 1.77 | **16.3 bp** |
| sensitivity: spot maker at T3 | 0.22% | 44.0 bp | 0.19 | 0.89 | 1.22 | 1.32 | 58.7 bp |
| sensitivity: spot taker at T3 | 0.38% | 78.2 bp | −0.19 | 0.47 | 0.84 | 0.97 | 104.3 bp |

Fee sources and the maker-profile caveat (the stop exits as taker, so the maker row is a best case) are as in `BTC.md` §4.

## 5. Invalidation levels

**Market structure** (research context; the engine itself uses the per-trade bracket)
- **Crisis extends:** a daily close **below 1,300** (Binance capitulation low; 1,317.29 on Kraken).
- **Relative-strength thesis fails:** ETH/BTC daily close **below 0.0284** (SMA20). That would undo the "BTC-specific selloff" read.
- **Repair levels:** a daily close above **1,611** (the 2026-12-03 close, before the capitulation day), then SMA20 at ~1,687.
- Exit from the crisis regime is defined on BTC (regime report §9). The engine regime is shared, and ETH has no separate exit.

**Engine thesis kill criteria for Phase 4a:** the same rules as `BTC.md` §5, evaluated **per symbol** as well as pooled. If ETH alone shows net expectancy ≤ 0 under `perp_taker` while BTC is positive, propose dropping ETH from the universe through `candidates/`.

## 6. Reflex schema parameter block (proposal → `candidates/`, NOT live)

```toml
# candidates/research/eth_params.toml  (proposal; not loaded by runtime)
[symbol]
id = "ETH"                     # envelope only; never sent to the model [spec §4.1]
reference_book = "ETH/USD"     # [proposal] USD-quoted; the GBP book fails G13 (15.7 bp at snapshot)

[cadence]
decision_clock = "5m"          # [spec §2.2]
snapshot_token_budget = 360    # [spec §4.1 rev 2]
ensemble_k = 5                 # [spec §3 rev 2]

[bracket]                      # [spec §2.3]: identical to BTC; shared calibration
stop_atr_mult = 1.5
stop_clip_bp = [25, 250]
tp_mult_of_stop = 2.0
time_stop_bars = 12

[gates]                        # [spec §5.2], restated
block_regimes = ["crisis"]     # G3; currently ACTIVE
confidence_min_exclusive = 0.80
setup_quality_min = 2
toxic_flow_allowed = false
risk_state_required = "safe"
calib_edge_buffer = 0.03
max_spread_bp = 3.0
min_l5_depth_mult = 5.0

[phase4a]
cost_profiles = ["uk_spot_maker", "uk_spot_taker", "perp_taker"]   # [spec §2.1]
long_only_for_spot_profiles = true   # [spec §2.1]
min_resolved_samples = 300           # [spec §2.4]
report_brier_per_symbol = true       # [proposal] in addition to the pooled score
atr_floor_bp = { uk_spot_maker = 106.7, uk_spot_taker = "disabled", perp_taker = 16.3 }   # [proposal], see BTC.md §6
```

## Sources
- Kraken public API: `/0/public/AssetPairs`, `/Depth`, `/Ticker`, `/OHLC` (interval 5 and 1440). Fetched 2026-12-05 02:40–03:01 UTC.
- Fees: [Kraken Pro fees (UK)](https://www.kraken.com/en-gb/pro/fees); [Kraken blog, new fee tiers (2026-07-09)](https://blog.kraken.com/product/pro/new-kraken-pro-fee-tiers); [Hyperliquid fees](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees). Fetched 2026-12-05.
- Binance and DefiLlama figures: see `../00_market_regime.md` (retrieved 2026-12-05 02:29–02:40 UTC).
- Spec: `specs/01_system_spec.md` §2.1–2.4, §3, §4.1, §5.1–5.2.
