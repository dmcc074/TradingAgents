# AERO — Aero (merged Aerodrome + Velodrome)

> **MANUAL BRAIN WATCHLIST ONLY. EXCLUDED FROM THE 5m REFLEX LOOP** (operator decision, 2026-12-05).
> The autonomous engine is scoped to BTC and ETH (spec §4.1: shared calibration, spread ≤ 3 bp). Nothing in this file is a Reflex input, a `candidates/` proposal or an order.
> Any position in this asset is a discretionary, operator-placed spot trade, outside the automated risk engine.

**Snapshot:** 2026-12-05 ~02:31 UTC · **Regime context:** `crisis`. **No entry while the regime is `crisis`.**
**Thesis in one line:** this is the cheapest token in the screen on holders' revenue (about 2.3× MCap / annualized), and revenue is *growing* after the merger. The market is pricing either emission-funded revenue or a merger failure, and the thesis is that it is mispricing a cash-flowing DEX.

---

## 1. Tokenomics & value accrual

| Metric | Value | Source |
|---|---|---|
| Price | $0.3046 | CoinGecko `/coins/aero`, 02:31:53 UTC |
| Circulating / total supply | 793.69M / 2,135.58M (**37.2%** circulating); max supply not set | CoinGecko |
| Market cap / FDV | $241.8M / $650.5M | CoinGecko |
| Token ATH / ATL (post-merger token) | $0.7845 (2026-10-23) / **$0.2951 (2026-12-04)** | CoinGecko |
| Fees 30d / prior 30d | $11.1M / $10.6M (+5%) | DefiLlama (parent#aero-protocol) |
| Holders revenue 30d / prior 30d | **$8.8M / $7.5M (+17%)** | DefiLlama `dailyHoldersRevenue` |
| Holders revenue 1y | $85M (includes pre-merger Aerodrome) | DefiLlama |
| MCap / annualized holders rev | **2.3×** | derived |
| FDV / annualized holders rev | 6.1× | derived |
| TVL | $210.7M (30d ago $319.0M; 90d $366.4M; 1y $480.1M; peak $1,355M on 2024-12-17) | DefiLlama `/protocol/aero-protocol` |
| TVL by chain | Base $182.5M · Ethereum $9.2M · OP $6.8M · Robinhood Chain $3.6M · Arbitrum $3.3M · Ink $2.5M | DefiLlama |
| Weekly emissions (post-merger) | `[UNVERIFIED - REQUIRES LIVE FEED]` | — |
| Active users / top-holder concentration | `[UNVERIFIED]` | — |

**How value accrues:** at merger launch, **100% of exchange revenue goes to staked AERO (sAERO)**. That is a direct cash-flow share. The ve(3,3) weekly voting was replaced by **revenue-linked "Gauge Caps"**, with a long-term target of **average rewards ≈ 1.2× projected revenue**. The Aero Foundation **Momentum Fund** buys AERO and stakes it (243K, then 503K AERO in recent reported tranches). Predecessor programs bought or locked about 110M AERO (about 11% of circulating per Aero docs, as relayed by press). *(TokenPost, Coinpaprika, cryptonews.net. Secondary sources.)*

**Merger mechanics (confirmed by multiple outlets):** live 2026-10-21 (20:00 ET). Legacy AERO converted 1:1 and VELO at 0.044 new AERO. Supply split about 94.5% to Aerodrome holders and 5.5% to Velodrome holders. The conversion is irreversible.

## 2. Catalysts vs speculation

**Confirmed / dated**
- The merger is complete (2026-10-21). Revenue-capped emissions are in effect.
- Momentum Fund buyback-and-stake is ongoing (tranche dates `[UNVERIFIED]`).

**Speculation / unconfirmed**
- Robinhood Chain / Arc / Ink liquidity ramp. Currently small ($3.6M TVL on Robinhood Chain).
- Coinbase/Base-ecosystem tailwinds (for example a Base token, or deeper Coinbase routing). **Pure speculation. No dated source.**

## 3. Aggressive bear case

1. **Revenue may be emission-subsidized.** If rewards run near 1.2× revenue, LPs are paid more in AERO than the protocol earns. Holders' revenue is real, but **non-staked holders are diluted** by roughly the revenue amount. The 2.3× multiple ignores this. Net of emissions, the "real" yield could be near zero or negative. Emission data is `[UNVERIFIED]`, so this bear case cannot be ruled out.
2. **TVL is collapsing.** It is −34% over 30d and −84% from peak. A DEX with shrinking liquidity loses routing share, and fee growth this month is likely **crash-volume transient**.
3. **Single-chain dependence.** 87% of TVL is on Base. Coinbase could favour another venue, or launch a native DEX, or Uniswap v4 hooks on Base could take flow.
4. **Overhang.** Only 37% of total supply circulates. Ve-lock expiries and conversion of legacy veNFTs could release supply. Schedule `[UNVERIFIED]`.
5. **Merger execution risk.** The 2026-10-23 post-merger high to the 12-04 low is −62%. The market has already voted against the merged token's first six weeks.
6. **Thin perp market.** Binance AERO OI is $12M. Liquidity for sizing is poor.

## 4. Hard invalidation

- **Price:** a daily close below **$0.270** (under the Jan–Feb 2026 lows of 0.2720–0.2729 on the Binance perp; the only lower print is the 2025-10-10 wick at 0.2309).
- **On-chain:** 30d holders revenue below **$5.0M**, or TVL below **$150M** (DefiLlama).
- **Event:** Gauge Caps raised so that rewards exceed 1.5× revenue, any suspension of revenue distribution to sAERO, or a Momentum Fund halt.

## 5. Manual trade plan (watchlist reference. Not a Reflex input, not a `candidates/` proposal)

| Field | Value |
|---|---|
| Regime filter | `mean_reverting` or `trending` only. Block on `crisis` and `high_vol` (RV30 is 88%). |
| Reference entry | $0.3046 (snapshot. **Not an order.**) |
| Invalidation stop | **$0.270** daily close |
| Base target | $0.393 (SMA20 on Binance perp) |
| Payoff asymmetry `b` | (0.393 − 0.3046) / (0.3046 − 0.270) = **2.55** |
| Stretch target | $0.545 (SMA50), which gives `b` = 6.9 |
| Extra gates | Liquidity cap: max position ≤ 1% of 24h volume ($77.2M CoinGecko 24h volume at snapshot) |

### Market structure at snapshot (Binance USDⓈ-M perp AEROUSDT, history includes pre-merger AERO)
SMA20 0.3933 · SMA50 0.5450 · SMA200 0.5327 · 30d range 0.2874–0.6320 · RV30 88% · funding 30d mean 0.0042%/8h (last −0.0056%) · OI $27M → $12M (11-06 → 12-05).

## Sources
- CoinGecko API `/coins/aero` (2026-12-05 02:31 UTC); DefiLlama `/overview/fees`, `/protocol/aero-protocol`; Binance futures klines/funding/OI
- [Dealroom, merger into Aero](https://dealroom.co/news/165194-aerodrome-and-velodrome-merge-into-aero-a-single-dex-across-seven-chains/); [TokenPost, revenue-linked emissions](https://www.tokenpost.com/news/business/36131); [Coinpaprika, merger terms](https://coinpaprika.com/news/aerodrome-velodrome-merge-aero-seven-networks); [cryptonews.net, merger launch terms](https://cryptonews.net/news/defi/33570074/)
- [cryptonews.net, Momentum Fund 243K](https://cryptonews.net/news/altcoins/33704314/); [cryptonews.net, Momentum Fund 503K](https://cryptonews.net/news/altcoins/33776807/); [HTX, ve(3,3) retired](https://www.htx.com/news/after-two-delays-merger-goes-live-aero-bids-farewell-to-the-XtLFfw4l/)

## 6. UK spot liquidity reference (Kraken public API, 2026-12-05 02:40 UTC, single snapshot)

| Pair | Spread | L5 depth bid / ask | 24h volume | Order size at L5 ≥ 5× notional (reference) |
|---|---|---|---|---|
| AERO/USD | 13.4 bp | $11.5k / $4.3k | $1.6M | ≈ $0.9k |

- Listed on Kraken spot (`/0/public/AssetPairs`). **Whether it can be traded from a Kraken UK retail account: `[UNVERIFIED]`.** The public API does not show geographic restrictions. Check this in the Kraken UK app if Kraken is shortlisted.
- **Venue framing:** the system is **paper-only and venue-agnostic** (spec §2.1). Kraken is one candidate UK spot venue, not the selected venue. These figures show manual sizing capacity only. Gate G13 belongs to the 5m Reflex loop, which excludes this asset, so it does not apply here.
- Live UK retail execution would be **spot only**, because the FCA retail crypto-derivatives ban (PS20/10) rules out perps unless the operator holds Professional Client status.
- Book note: Thin ask side.
- A single snapshot taken during a crisis. Repeat over ≥ 7 days before relying on it.
- Source: https://api.kraken.com/0/public/Depth, /Ticker (fetched 2026-12-05 02:40 UTC)
