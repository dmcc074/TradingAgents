# PUMP — pump.fun

> **MANUAL BRAIN WATCHLIST ONLY. EXCLUDED FROM THE 5m REFLEX LOOP** (operator decision, 2026-12-05).
> The autonomous engine is scoped to BTC and ETH (spec §4.1: shared calibration, spread ≤ 3 bp). Nothing in this file is a Reflex input, a `candidates/` proposal or an order.
> Any position in this asset is a discretionary, operator-placed spot trade, outside the automated risk engine.

**Snapshot:** 2026-12-05 ~02:31 UTC · **Regime context:** `crisis`. **No entry while the regime is `crisis`.**
**Thesis in one line:** this is the lowest multiple on trailing holders' revenue among large caps (2.7× MCap / 1y holders revenue), backed by a revenue-funded buyback. Revenue is **in decline** (−35% 30d over 30d), so it is a cheap-for-a-reason setup that needs a memecoin-activity rebound.

---

## 1. Tokenomics & value accrual

| Metric | Value | Source |
|---|---|---|
| Price | $0.0021717 | CoinGecko `/coins/pump-fun`, 02:31:53 UTC |
| Circulating / total / max supply | 350.97B / 818.83B / 1,000B (**42.9%** of total) | CoinGecko |
| Burned | 181.20B PUMP | Tokenomist (2026-12-05 02:34 UTC) |
| Market cap / FDV | $762.8M / $1,779.6M | CoinGecko |
| ATH / ATL | $0.008819 (2025-09-14) / $0.001155 (2026-06-25) | CoinGecko |
| Allocation | ICO 33% · Community & Ecosystem 24% · Team 20% · Existing Investors 13% · Livestreaming 3% · Liquidity/Exchanges 2.6% · Ecosystem Fund 2.4% · Foundation 2% | Tokenomist |
| Fees 30d / prior 30d / 1y | $91.2M / $156.1M (−42%) / $1,242M | DefiLlama (parent#pump) |
| Revenue 30d / prior 30d / 1y | $36.4M / $56.1M (**−35%**) / $485M | DefiLlama |
| Holders revenue 30d / prior 30d / 1y | $15.9M / $25.4M (**−38%**) / **$281M** | DefiLlama |
| MCap / 1y holders revenue | **2.7×** (30d annualized: 4.0×) | derived |
| FDV / annualized holders revenue | 9.2× | derived |
| TVL (PumpSwap etc.) | $197.7M (30d ago $328.5M; peak $407.9M on 2026-10-05) | DefiLlama `/protocol/pump` |
| Active users / top-holder concentration | `[UNVERIFIED]` | — |

**How value accrues:** a protocol buyback is funded by a share of fees (bonding curve, PumpSwap, Terminal). The **current share is disputed**: some sources say about 50% since April 2026, while earlier reports say about 98–100%. DefiLlama attributes $15.9M of holders revenue over 30d, about 44% of the $36.4M revenue, which is consistent with a roughly 50% split. Bought tokens are burned per Tokenomist's burned figure of 181.2B, though buyback-to-burn reconciliation is `[UNVERIFIED]`. Holders receive no direct distribution.

## 2. Catalysts vs speculation

**Confirmed / dated**
- **No upcoming cliff unlock** per Tokenomist (02:34 UTC today). 45.46% of supply is still locked under linear vesting that runs into 2029 (Tokenomist via press). Prior big releases were in July 2026 (about 82.5B) and on 2026-08-12 (6.875B), per press.
- Revenue is published live on DefiLlama, so buyback scale is observable.

**Speculation / unconfirmed**
- A memecoin cycle restart. That depends on SOL and risk appetite (SOL is −43% over 30d, and Binance SOL funding was negative in 31 of 90 periods).
- Product expansion (pump.fun Perps is listed as a DefiLlama child protocol; volume `[UNVERIFIED]`).

## 3. Aggressive bear case

1. **Secular revenue decline.** Fees fell −42% and revenue −35% month over month. Memecoin launchpad revenue is the most pro-cyclical line in crypto. In a `crisis` regime it can fall a further 50–70%. The trailing multiple overstates value.
2. **Buyback dilution of intent.** The share of revenue spent on buybacks reportedly fell from about 100% to about 50%, and H1-2026 buybacks were reportedly 67% below H2-2025 while revenue fell only 18% (Odaily/KuCoin). The team is choosing to retain cash, a governance signal against holders.
3. **Insider selling.** Press reports pump.fun-linked wallets selling about $10M of PUMP over six days. The date is `[UNVERIFIED]`.
4. **Legal overhang.** Class-action litigation over memecoin losses and "unregistered securities" claims (Coinmonks 2026 outlook). Status `[UNVERIFIED]`.
5. **Ongoing linear unlocks.** Team (20%) and investors (13%) vest through 2029. With no cliff there is still a constant drip.
6. **Competition.** BONK.fun, Raydium LaunchLab and others continue to compete. DefiLlama shows BONK.fun at $1.1M holders revenue over 30d.

## 4. Hard invalidation

- **Price:** a daily close below **$0.00155** (under the March 2026 low of 0.001562; the June 2026 ATL is 0.001149).
- **On-chain:** 30d revenue below **$20M** (−45% from current) or 30d holders revenue below **$8M** (DefiLlama).
- **Event:** a further cut to the buyback allocation, an adverse court ruling in the class action, or a confirmed team or investor wallet dump above $25M within 30d.

## 5. Manual trade plan (watchlist reference. Not a Reflex input, not a `candidates/` proposal)

| Field | Value |
|---|---|
| Regime filter | `trending` (up) only. Block on `crisis`, `high_vol` (RV30 109%) and `mean_reverting`. The thesis needs activity expansion. |
| Pre-condition | DefiLlama 7d revenue above the prior 7d for 2 consecutive weeks |
| Reference entry | $0.0021717 (snapshot. **Not an order.**) |
| Invalidation stop | **$0.00155** daily close |
| Base target | $0.0026 (SMA20), which gives `b` = (0.0026 − 0.00217) / (0.00217 − 0.00155) = **0.69** |
| Stretch target | $0.0031 (SMA200), which gives `b` = **1.49** |
| Note | **Fails asymmetry at the current price.** Becomes viable only nearer about $0.0017 or on confirmed revenue re-acceleration. |

### Market structure at snapshot (Binance USDⓈ-M perp PUMPUSDT)
SMA20 0.0026 · SMA50 0.0035 · SMA200 0.0031 · 30d range 0.001969–0.004175 · RV30 109% · funding 30d mean 0.0025%/8h (last −0.0124%) · OI $62M → $34M (11-06 → 12-05).

## Sources
- CoinGecko API `/coins/pump-fun` (2026-12-05 02:31 UTC); DefiLlama `/overview/fees`, `/protocol/pump`; Binance futures klines/funding/OI
- [Tokenomist, pump.fun buyback/supply](https://tokenomist.ai/pump-fun/buyback) (updated 2026-12-05 02:34 UTC; buyback totals paywalled)
- [Odaily, why PUMP is shorted](https://www.odaily.news/en/post/5209831); [KuCoin flash, shrinking buybacks](https://www.kucoin.com/news/flash/pump-faces-1-25m-unlock-pressure-amid-shrinking-buybacks); [CryptoBriefing, 6.875B unlock](https://cryptobriefing.com/pump-fun-pump-token-unlock-pressure/); [Yahoo Finance, $350M buybacks](https://finance.yahoo.com/markets/crypto/articles/pump-fun-350-million-pump-210555552.html); [Coinmonks, 2026 outlook & lawsuit](https://medium.com/coinmonks/pump-fun-2026-outlook-revenue-lawsuit-risks-token-unlocks-and-the-98-6-rug-pull-problem-0a85252c5da2)

## 6. UK spot liquidity reference (Kraken public API, 2026-12-05 02:40 UTC, single snapshot)

| Pair | Spread | L5 depth bid / ask | 24h volume | Order size at L5 ≥ 5× notional (reference) |
|---|---|---|---|---|
| PUMP/USD | 9.3 bp | $5.3k / $10.1k | $3.0M | ≈ $1.1k |

- Listed on Kraken spot (`/0/public/AssetPairs`). **Whether it can be traded from a Kraken UK retail account: `[UNVERIFIED]`.** The public API does not show geographic restrictions. Check this in the Kraken UK app if Kraken is shortlisted.
- **Venue framing:** the system is **paper-only and venue-agnostic** (spec §2.1). Kraken is one candidate UK spot venue, not the selected venue. These figures show manual sizing capacity only. Gate G13 belongs to the 5m Reflex loop, which excludes this asset, so it does not apply here.
- Live UK retail execution would be **spot only**, because the FCA retail crypto-derivatives ban (PS20/10) rules out perps unless the operator holds Professional Client status.
- A single snapshot taken during a crisis. Repeat over ≥ 7 days before relying on it.
- Source: https://api.kraken.com/0/public/Depth, /Ticker (fetched 2026-12-05 02:40 UTC)
