# AAVE — Aave

> **MANUAL BRAIN WATCHLIST ONLY. EXCLUDED FROM THE 5m REFLEX LOOP** (operator decision, 2026-12-05).
> The autonomous engine is scoped to BTC and ETH (spec §4.1: shared calibration, spread ≤ 3 bp). Nothing in this file is a Reflex input, a `candidates/` proposal or an order.
> Any position in this asset is a discretionary, operator-placed spot trade, outside the automated risk engine.

**Snapshot:** 2026-12-05 ~02:33 UTC · **Regime context:** `crisis`. **No entry while the regime is `crisis`.**
**Thesis in one line:** the dominant lending franchise ($13.7B TVL) trades at about 12.7× trailing revenue and 7.6× annualized 30d revenue, at **−88.7% from ATH**, with near-full float and a programmatic buyback. The price may be discounting the April 2026 KelpDAO bad-debt event more than the recovered franchise warrants.

---

## 1. Tokenomics & value accrual

| Metric | Value | Source |
|---|---|---|
| Price | $74.71 | CoinGecko `/coins/aave`, 02:32:56 UTC |
| Circulating / max supply | 15.445M / 16.000M (**96.5%**) | CoinGecko |
| Market cap / FDV | $1.154B / $1.196B | CoinGecko |
| ATH | $661.69 (2021-05-18), now −88.7% | CoinGecko |
| Fees 30d / prior 30d / 1y | $63.0M / $39.8M (+58%) / $600M | DefiLlama (parent#aave) |
| Revenue 30d / prior 30d / 1y | **$12.5M / $6.1M (+103%) / $91M** | DefiLlama |
| Holders revenue (DefiLlama tag) 30d / 1y | $0 / $15M | DefiLlama. Buybacks are likely untagged (see below). |
| MCap / 1y revenue | **12.7×** (30d annualized: 7.6×) | derived |
| TVL (supplied, net) | $13.67B (30d ago $16.14B; 90d $18.48B; 1y $31.66B; **peak $45.81B on 2025-10-07**) | DefiLlama `/protocol/aave` |
| Borrowed | $9.85B (Ethereum $8.35B, Plasma $0.39B, Base $0.29B) | DefiLlama |
| Active users / top-holder concentration | `[UNVERIFIED]` | — |

**How value accrues:**
- **Aavenomics 3.0** was reported live on 2026-06-27, with "immutable automated AAVE buybacks and revenue routing" and reduced DAO spending (The Defiant). Under the "Aave Will Win" framework, 100% of revenue from Aave Protocol, GHO and Aave-branded products goes to the DAO treasury (forum, secondary).
- Buyback budget history: about $50M/yr, cut to about $30M/yr in March 2026 (TokenLogic forum, 2026-02-28 proposal, more than 205K AAVE bought in under a year). **Paused 2026-04-19** after the rsETH incident (ARFC "Pause AAVE Buybacks"). The current run-rate after Aavenomics 3.0 is `[UNVERIFIED]`.
- stkAAVE / Umbrella safety module: AAVE stakers are first-loss capital. That is **negative** value accrual in a tail event.

## 2. Catalysts vs speculation

**Confirmed / dated**
- **2026-04-18 KelpDAO exploit:** about $290M of unbacked rsETH was minted through a LayerZero bridge exploit and used as Aave collateral. Aave's incident report modelled $123.7M (socialized) to $230.1M (L2-isolated) of bad debt. Arkham (via CoinDesk, 2026-04-26) reported that **about $160M of about $200M had been raised** for recapitalization, mainly from Mantle and the Aave DAO. *Final resolution `[UNVERIFIED]`.*
- Aave V4 is live (rsETH was frozen on V3 **and V4** per Stani Kulechov). An Equities Hub with tokenized stocks was announced (KuCoin flash). Launch dates `[UNVERIFIED]`.
- Aavenomics 3.0 automated buybacks (2026-06-27 report).

**Speculation / unconfirmed**
- Buyback re-acceleration on higher revenue. Revenue is +103% month over month, but see bear case #1.
- RWA growth through Aave Horizon (a DefiLlama child protocol). Size `[UNVERIFIED]`.

## 3. Aggressive bear case

1. **Revenue spike is crash-driven.** The +58% fees and +103% revenue in 30d coincide with a liquidation cascade. Liquidation bonuses and fees are **non-recurring**. Normalize to the 1y base ($91M) and the multiple is 12.7×. Normalize to the post-hack trough and it is worse.
2. **Secular TVL bleed.** TVL is −70% from its 2025-10 peak and −57% YoY. Part of this is price, part is the post-hack run (press cites about $10B of withdrawals). A lender's earnings are a function of borrow demand, which collapses in `crisis` regimes.
3. **Collateral contagion.** Aave accepts LST/LRT and bridged collateral. A KelpDAO-type repeat (bridge or oracle failure) during this drawdown would hit stkAAVE/Umbrella **first**. AAVE is structurally short tail risk.
4. **Buyback is unreliable.** Cut 40% in March, paused in April. Holders cannot count on it.
5. **Competition.** Morpho fees were +85% over 30d ($47.6M, versus Aave's $63.0M), so curated-vault lenders are taking share. Sky/Spark, Euler and Jupiter Lend compete as well.
6. **Concentration.** 85% of TVL is on Ethereum mainnet, and governance is concentrated among a few delegates. Holder data `[UNVERIFIED]`.

## 4. Hard invalidation

- **Price:** a daily close below **$57.00** (under the post-hack low of 57.73 on 2026-06-06, Binance perp).
- **On-chain:** TVL below **$10B**, or 30d revenue below **$5M** (DefiLlama).
- **Event:** any new bad-debt event over $25M, an Umbrella/stkAAVE slashing, or the buyback program paused again.

## 5. Manual trade plan (watchlist reference. Not a Reflex input, not a `candidates/` proposal)

| Field | Value |
|---|---|
| Regime filter | `mean_reverting` or `trending`. Block on `crisis` and `high_vol` (RV30 93%). |
| Pre-condition | No active Aave governance incident (forum or Chaos Labs alerts, operator-checked) |
| Reference entry | $74.71 (snapshot. **Not an order.**) |
| Invalidation stop | **$57.00** daily close |
| Base target | $96.0 (SMA20), which gives `b` = (96.0 − 74.71) / (74.71 − 57.00) = **1.20** |
| Stretch target | $117.6 (SMA50), which gives `b` = **2.42** |

### Market structure at snapshot (Binance USDⓈ-M perp AAVEUSDT)
SMA20 96.00 · SMA50 117.64 · SMA200 110.13 · 30d range 71.02–134.65 · RV30 93% · funding 30d mean 0.0040%/8h · OI 388.7K → 395.2K AAVE, $50M → $31M.

## Sources
- CoinGecko API `/coins/aave` (2026-12-05 02:32 UTC); DefiLlama `/overview/fees`, `/protocol/aave` (incl. "KelpDAO hack" hallmark); Binance futures klines/funding/OI
- [CoinDesk, Aave raises ~$160M of $200M (2026-04-26)](https://www.coindesk.com/business/2026/04/26/aave-raises-nearly-80-of-the-usd200-million-it-needs-to-cover-bad-debt-left-by-kelp-dao-exploit); [Forbes, $200M bad debt (2026-04-18)](https://www.forbes.com/sites/digital-assets/2026/04/18/withdraw-now-inside-aaves-sudden-200m-bad-debt-crisis/); [The Defiant, Kelp DAO limbo](https://thedefiant.io/newsletter/defi-daily/defi-still-in-limbo-after-290m-kelp-dao-hack); [coin360, Aave bad debt](https://coin360.com/news/kelpdao-bridge-exploit-aave-bad-debt-defi-tvl-drop)
- [Aave governance, Pause AAVE Buybacks ARFC](https://governance.aave.com/t/arfc-pause-aave-buybacks/24686); [Aave governance, Buybacks update ARFC](https://governance.aave.com/t/arfc-aave-buybacks-program-an-update/23290?page=2); [The Defiant, Aavenomics 3.0 live](https://thedefiant.io/news/defi/aave-confirms-aavenomics-3-0-live-buybacks-dao-spending-cut); [KuCoin flash, V4 Equities Hub](https://kucoin.com/news/flash/aave-unveils-aavenomics-3-0-and-v4-equities-hub-with-7-tokenized-stocks)

## 6. UK spot liquidity reference (Kraken public API, 2026-12-05 02:40 UTC, single snapshot)

| Pair | Spread | L5 depth bid / ask | 24h volume | Order size at L5 ≥ 5× notional (reference) |
|---|---|---|---|---|
| AAVE/USD | 6.8 bp | $4.0k / $1.2k | $3.6M | ≈ $0.25k |
| AAVE/GBP | 52.5 bp | £5.0k / £3.5k | £0.07M | ≈ £0.7k |

- Listed on Kraken spot (`/0/public/AssetPairs`). **Whether it can be traded from a Kraken UK retail account: `[UNVERIFIED]`.** The public API does not show geographic restrictions. Check this in the Kraken UK app if Kraken is shortlisted.
- **Venue framing:** the system is **paper-only and venue-agnostic** (spec §2.1). Kraken is one candidate UK spot venue, not the selected venue. These figures show manual sizing capacity only. Gate G13 belongs to the 5m Reflex loop, which excludes this asset, so it does not apply here.
- Live UK retail execution would be **spot only**, because the FCA retail crypto-derivatives ban (PS20/10) rules out perps unless the operator holds Professional Client status.
- Book note: The GBP pair is very wide. The USD pair is the liquid one.
- A single snapshot taken during a crisis. Repeat over ≥ 7 days before relying on it.
- Source: https://api.kraken.com/0/public/Depth, /Ticker (fetched 2026-12-05 02:40 UTC)
