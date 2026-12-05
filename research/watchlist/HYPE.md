# HYPE — Hyperliquid

> **MANUAL BRAIN WATCHLIST ONLY. EXCLUDED FROM THE 5m REFLEX LOOP** (operator decision, 2026-12-05).
> The autonomous engine is scoped to BTC and ETH (spec §4.1: shared calibration, spread ≤ 3 bp). Nothing in this file is a Reflex input, a `candidates/` proposal or an order.
> Any position in this asset is a discretionary, operator-placed spot trade, outside the automated risk engine.

**Snapshot:** 2026-12-05 ~02:31 UTC · **Regime context:** `crisis` (see `../00_market_regime.md`). **No entry while the regime is `crisis`.**
**Thesis in one line:** this is the highest-quality cash flow in crypto. Holders' revenue is about $90M/month and is *rising* into the crash, but the stock of unvested supply (FDV about 4× MCap) is the core risk.

---

## 1. Tokenomics & value accrual

| Metric | Value | Source |
|---|---|---|
| Price | $57.41 | CoinGecko `/coins/hyperliquid`, 02:31:53 UTC |
| Circulating / total / max supply | 237.61M / 949.75M / 1,000M | CoinGecko |
| Circulating / total supply | **25.0%** | derived |
| Market cap / FDV | $13.64B / **$54.53B** | CoinGecko |
| Burned | 49.95M HYPE | Tokenomist (updated 2026-12-05 02:34 UTC) |
| Allocation | Genesis 31.00% · Future Emissions & Community Rewards 38.89% · Core Contributors 23.80% · Hyper Foundation 6.00% · Grants 0.30% · HIP-2 0.01% | Tokenomist |
| ATH | $97.96 (2026-09-23), now −41.4% | CoinGecko |
| Fees 30d / 1y | $118.1M / $917M | DefiLlama `/overview/fees` (parent#hyperliquid) |
| Revenue = holders revenue, 30d | **$90.0M**, up from $68.1M the prior 30d (**+32%**) | DefiLlama `dailyHoldersRevenue` |
| Holders revenue, 1y | $698M | DefiLlama |
| MCap / annualized holders rev | 12.5× (on 1y: 19.5×) | derived |
| FDV / annualized holders rev | 50.2× | derived |
| TVL | $7.05B (30d ago $8.06B; peak $9.07B on 2026-09-24; 1y ago $4.33B) | DefiLlama `/protocol/hyperliquid` |
| Active users | `[UNVERIFIED]`. The Block (2026-11-13) reports "record daily traders" in Q3 with no figure. | — |
| Top-holder concentration | `[UNVERIFIED - REQUIRES LIVE FEED]` (no on-chain holder query performed) | — |

**How value accrues:** nearly all protocol revenue flows to the **Assistance Fund, which buys HYPE on the open market**. DefiLlama classes 100% of revenue as holders revenue. Secondary press (late Nov 2026) estimates the AF bought about 1M HYPE (about $65M) over the prior month. A separate USDC reserve-yield stream (Circle AQAv2) was expected to add over $15M in November for buybacks (TechFlowPost / The Defiant). **Whether that USDC payment was received: `[UNVERIFIED]`.** Holders do not receive a direct cash distribution. Accrual is buy pressure plus supply removal.

## 2. Catalysts vs speculation

**Confirmed / dated**
- **2026-12-06: core-contributor unlock. RESOLVED (operator, 2026-12-05):** the actual claim is **60K HYPE (about $3.5M at $57.41)**, confirmed by an official announcement on 2026-11-28. The **9.92M HYPE** figure is the theoretical vesting-schedule amount, not the amount claimed. This matches Tokenomist's 60.00K figure (02:34 UTC today).
  - *Brain note:* a web search on 2026-12-05 did **not** find the 2026-11-28 announcement itself, so its link is still missing (`[SOURCE LINK PENDING]`). Separately, 9.92M HYPE equals the size of the **2025-11-29 cliff unlock** reported by Cointelegraph and CoinMarketCap. That suggests the TokenPost figure carried over an old schedule number. The impact is now immaterial: 60K HYPE (about $3.4M) is roughly 1.1 days of Assistance Fund buybacks at the 30d run rate ($90M/30d).
- **2026-12-08/09: FOMC** (macro binary; see regime report).
- HIP-3 builder-deployed markets (equity/commodity perps) are live. The Block (2026-11-13) reports Hyperliquid OI ahead of Bybit, Kraken and OKX, Q3 revenue +22% to $191M, and stock-linked perp volume +161% to $153.8B.

**Speculation / unconfirmed**
- More ETF/index inclusion. TokenPost referenced a Franklin crypto index ETF addition, but the date and status are `[UNVERIFIED]`.
- Fresh AF buyback acceleration from USDC yield. Expected, not confirmed.

## 3. Aggressive bear case

1. **Dilution wall.** Only 25% of total supply circulates. Future Emissions & Community Rewards (38.89%) plus Core Contributors (23.80%) leave about **$41B of FDV not in float**. At $90M/month of buybacks, the AF absorbs about 1.6M HYPE/month at current prices, so any acceleration of unlocks or emissions can overwhelm it.
2. **Revenue is crash-reflexive.** The 30d revenue jump (+32%) is partly **liquidation-driven volatility revenue**. Secondary press reported 24h volume of $10.3B on 2026-11-25, down 36.6% from the prior period. If volume normalizes after the crash, holders' revenue can halve.
3. **Builder concentration.** Trade.xyz reportedly does about 30% of total volume and over 90% of the builder share (secondary). One builder's exit or regulatory action against equity perps (a securities-law exposure) hits a major growth line.
4. **Competition.** Lighter (LIT) revenue is +17% over 30d, and Aster and CEX perps keep competing. Perp DEX fee rates trend toward zero.
5. **Technical/operational.** A single-chain, validator-set concentration and bridge risk ($87M on Arbitrum per DefiLlama). Any HLP vault loss or oracle manipulation event is a tail risk.
6. **Reflexive downside.** The price chart is relatively strong (+70% over 1y), so the holder base sits on gains and may sell into a broad crypto unwind.

## 4. Hard invalidation

- **Price:** a daily close below **$51.00** (under the July 2026 swing low of 51.107 and the June low of 52.636 on the Binance perp). That is a loss of the entire post-June base.
- **On-chain:** 30d holders revenue below **$45M** (−50% from current), or TVL below **$5.0B** (DefiLlama).
- **Event:** any core-contributor or emissions release far above the claimed amounts (for example, a future monthly claim ≥ 1M HYPE) that moves to exchanges (track recipient wallets). Also any AF buyback suspension or redirection.

## 5. Manual trade plan (watchlist reference. Not a Reflex input, not a `candidates/` proposal)

| Field | Value |
|---|---|
| Regime filter | Allow only `trending` or `mean_reverting`. Block on `crisis` (current) and `high_vol`. |
| Reference entry | $57.41 (snapshot. **Not an order.**) |
| Invalidation stop | **$51.00** daily close |
| Base target | $71.3 (SMA200 on Binance perp, $71.34) |
| Payoff asymmetry `b` | (71.3 − 57.41) / (57.41 − 51.00) = **2.17** |
| Extra gates | No entry within 24h before the FOMC (the 2026-12-06 unlock is resolved as immaterial at 60K HYPE); Binance 8h funding below +0.03% |

### Market structure at snapshot (Binance USDⓈ-M perp HYPEUSDT)
SMA20 64.14 · SMA50 72.79 · SMA200 71.34 · 30d range 55.80–79.67 · RV30 77% · funding 30d mean 0.0033%/8h (last −0.0055%) · OI 5.12M → 5.30M HYPE (11-06 → 12-05), $393M → $327M.

## Sources
- CoinGecko API `/coins/hyperliquid` (2026-12-05 02:31 UTC); DefiLlama `/overview/fees`, `/protocol/hyperliquid` (02:31 UTC); Binance futures klines/funding/OI (02:32 UTC)
- [Tokenomist, Hyperliquid](https://tokenomist.ai/hyperliquid) (updated 2026-12-05 02:34 UTC)
- [TokenPost, Franklin ETF / 9.92M unlock](https://www.tokenpost.com/news/investing/64784); [BeInCrypto, monthly unlock schedule](https://beincrypto.com/hyperliquid-hype-token-monthly-unlock-schedule/); [Cointelegraph, 9.92M (~$314M) unlock 2025-11-29](https://cointelegraph.com/news/hyperliquid-314m-hype-unlock-sell-pressure-clarity); [CoinMarketCap, $314M unlock](https://coinmarketcap.com/academy/article/hyperliquid-faces-dollar314m-token-unlock-amid-pressure); [Tokenomist unlock events](https://tokenomist.ai/hyperliquid/unlock-events?event-type=past)
- [The Defiant, USDC yield for HYPE buybacks](https://thedefiant.io/news/tokens/hyperliquid-s-usdc-yield-program-gets-14-6-million-for-hype-buybacks); [TechFlowPost](https://www.techflowpost.com/en-US/article/34363)
- [The Block, OI overtakes Bybit/Kraken/OKX (2026-11-13)](https://www.theblock.co/news/markets/2026-11-13-hyperliquid-leapfrogs-bybit-kraken-okx-open-interest-as-q3-positions-grow-440053); [KuCoin flash, Trade.xyz share](https://www.kucoin.com/news/flash/trade-xyz-captures-over-half-of-hyperliquid-s-trading-volume-with-ai-chip-stocks-and-crude-futures)

## 6. UK spot liquidity reference (Kraken public API, 2026-12-05 02:40 UTC, single snapshot)

| Pair | Spread | L5 depth bid / ask | 24h volume | Order size at L5 ≥ 5× notional (reference) |
|---|---|---|---|---|
| HYPE/USD | 5.2 bp | $9.6k / $14.4k | $41.5M | ≈ $1.9k |

- Listed on Kraken spot (`/0/public/AssetPairs`). **Whether it can be traded from a Kraken UK retail account: `[UNVERIFIED]`.** The public API does not show geographic restrictions. Check this in the Kraken UK app if Kraken is shortlisted.
- **Venue framing:** the system is **paper-only and venue-agnostic** (spec §2.1). Kraken is one candidate UK spot venue, not the selected venue. These figures show manual sizing capacity only. Gate G13 belongs to the 5m Reflex loop, which excludes this asset, so it does not apply here.
- Live UK retail execution would be **spot only**, because the FCA retail crypto-derivatives ban (PS20/10) rules out perps unless the operator holds Professional Client status.
- Book note: Tightest book of the six. Maker (limit) entries are practical at small size.
- A single snapshot taken during a crisis. Repeat over ≥ 7 days before relying on it.
- Source: https://api.kraken.com/0/public/Depth, /Ticker (fetched 2026-12-05 02:40 UTC)
