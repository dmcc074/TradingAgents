# SKY — Sky (formerly MakerDAO)

> **MANUAL BRAIN WATCHLIST ONLY. EXCLUDED FROM THE 5m REFLEX LOOP** (operator decision, 2026-12-05).
> The autonomous engine is scoped to BTC and ETH (spec §4.1: shared calibration, spread ≤ 3 bp). Nothing in this file is a Reflex input, a `candidates/` proposal or an order.
> Any position in this asset is a discretionary, operator-placed spot trade, outside the automated risk engine.

**Snapshot:** 2026-12-05 ~02:33 UTC · **Regime context:** `crisis`. **No entry while the regime is `crisis`.**
**Thesis in one line:** the supply is fully circulating, emissions are disabled, and there is an active buy-and-burn, so on revenue alone SKY looks cheap (about 5× MCap / 1y revenue). **But USDS supply fell 42% in 30 days.** Treat this as a *conditional* thesis that waits on the stablecoin franchise stabilizing.

---

## 1. Tokenomics & value accrual

| Metric | Value | Source |
|---|---|---|
| Price | $0.04069 | CoinGecko `/coins/sky`, 02:32:56 UTC |
| Circulating / total / max supply | 23.266B / 23.445B / 23.463B (**99.2%** circulating) | CoinGecko |
| Market cap / FDV | $946.6M / $953.9M | CoinGecko |
| ATH / ATL | $0.10087 (2026-10-05) / $0.03583 (2025-02-02) | CoinGecko |
| Fees 30d / 1y | $27.0M / $378M | DefiLlama (parent#maker) |
| Revenue 30d / 1y | $14.3M / **$184M** | DefiLlama |
| Holders revenue 30d / prior 30d / 1y | $11.3M / $5.6M / **$58M** | DefiLlama |
| MCap / 1y revenue | **5.1×** | derived |
| MCap / 1y holders revenue | 16.3× (on 30d annualized: 6.9×, inflated by a one-time buyback; see §2) | derived |
| TVL | $3.48B (30d ago $4.94B; 90d $5.73B; 1y $6.50B) + $320M staking | DefiLlama `/protocol/sky` |
| **USDS supply** | **$3.79B now vs $6.50B 30d ago (−41.7%)**; 7d ago $3.12B | DefiLlama `/stablecoins` |
| DAI supply | $3.62B vs $3.92B 30d ago (−7.7%) | DefiLlama `/stablecoins` |
| Active users / top-holder concentration | `[UNVERIFIED]` | — |

**How value accrues:**
- The **Smart Burn Engine (SBE)** buys SKY on the Uniswap V2 SKY–USDS pool and burns it. The Sky Financial Dashboard showed about **99,000–102,300 USDS/day** of buybacks over 2026-11-12 to 11-18 (via The Defiant / cryptonews.net, 2026-11-20).
- New SKY emissions are reported as permanently disabled (secondary). The supply cap is 23.46B. CoinGecko's max supply of 23.463B is consistent with this.
- Staked SKY receives a share of rewards. Split figures conflict across sources (45/45/10 vs 36% to stakers): `[UNVERIFIED]`.
- Cumulative SBE spend is "> $120M since Feb 2025" in one source and "2.07B SKY for 131M USDS by 2026-11-10" in another: `[UNVERIFIED]`.

## 2. Catalysts vs speculation

**Confirmed / dated**
- **2026-11-19 15:03 ET to about 11-26: a one-time extra buyback of 5.25M USDS** (750K USDS/day × 7 days, burned). It ran through SBE-BEAM parameters, which reset afterward. *(cryptonews.net / The Defiant, 2026-11-20)* **This inflates the 30d holders-revenue figure. Use the 1y base.**

**Speculation / unconfirmed**
- More "extra" buybacks if the price keeps sliding. Discretionary, not scheduled.
- Institutional sUSDS treasury allocations (an earlier Galaxy $100M report; date `[UNVERIFIED]`).

## 3. Aggressive bear case

1. **Franchise run.** A 42% drop in USDS supply within 30d is a **deposit run** in all but name. DefiLlama's USDS series went from $6.50B to $3.12B (7d ago) and is now $3.79B. Revenue is a function of USDS/DAI outstanding × spread. If supply stays at today's level, forward revenue resets lower and the 5× multiple is an illusion. *(Mitigant to check: whether DefiLlama reclassified sUSDS/USDS wrappers, which is `[UNVERIFIED]`. A headline "USDS circulating supply falls 39% in one day" exists without detail.)*
2. **Rate compression.** Sky earns spread on RWA/T-bill and crypto collateral. Policy is on hold at 3.75–4.00%, which helps for now, but USDS savings-rate competition from USDe and others squeezes the spread.
3. **Collateral stress.** In a crisis tape, crypto-collateralized vaults face liquidations and potential bad debt. Sky TVL is −30% over 30d.
4. **Buybacks don't set a floor.** SKY is −59.7% from its 2026-10-05 ATH despite continuous SBE buying. At about $100K/day (about $36M/yr) the SBE is about 3.8% of MCap per year, which is not enough to offset outflows.
5. **Governance complexity.** Sky Atlas, Stars/Prime agents (Spark etc.) can capture revenue below the SKY layer. Holder accrual depends on discretionary governance parameters.
6. **Positioning.** Binance funding was negative in **47 of 90** periods, so persistent shorts exist. That could fuel a squeeze, but it also signals informed bearishness.

## 4. Hard invalidation

- **Price:** a daily close below **$0.0345** (under the 2025-10-10 range low of 0.03488 on the Binance perp, and below CoinGecko's ATL of $0.03583).
- **On-chain:** combined USDS + DAI supply below **$6.0B** (now $7.41B), or Sky TVL below **$2.5B** (DefiLlama).
- **Event:** SBE paused or redirected, any USDS depeg below $0.99 on DefiLlama price, or the reintroduction of SKY emissions.

## 5. Manual trade plan (watchlist reference. Not a Reflex input, not a `candidates/` proposal)

| Field | Value |
|---|---|
| Regime filter | `mean_reverting` only. Block on `crisis`, `high_vol` (RV30 114%) and `trending`-down. |
| Pre-condition | USDS + DAI supply 7d change ≥ 0 (stabilization) |
| Reference entry | $0.04069 (snapshot. **Not an order.**) |
| Invalidation stop | **$0.0345** daily close |
| Base target | $0.0463 (SMA20), which gives `b` = (0.0463 − 0.04069) / (0.04069 − 0.0345) = **0.91** |
| Stretch target | $0.0579 (SMA50), which gives `b` = **2.78** |
| Note | Base-case `b` < 1 **fails asymmetry at the current price**. Only attractive nearer the stop or after a confirmed franchise stabilization. |

### Market structure at snapshot (Binance USDⓈ-M perp SKYUSDT)
SMA20 0.0463 · SMA50 0.0579 · SMA200 0.0623 · 30d range 0.0361–0.0667 · RV30 114% · funding 30d mean −0.0040%/8h (47/90 negative) · OI 231.7M → 274.6M SKY, $15M → $11M.

## Sources
- CoinGecko API `/coins/sky` (2026-12-05 02:32 UTC); DefiLlama `/overview/fees`, `/protocol/sky`, `stablecoins.llama.fi/stablecoins` (02:35 UTC); Binance futures klines/funding/OI
- [cryptonews.net (The Defiant), Sky Council extra buybacks, 2026-11-20](https://cryptonews.net/news/defi/33781749/); [KuCoin flash, one-time 5.25M buyback](https://www.kucoin.com/news/flash/sky-announces-one-time-5-25m-sky-buyback-over-7-days)
- [Coinpaprika, Sky governance deep dive](https://coinpaprika.com/education/sky-makerdao-governance); [Coinmonks, buyback & staking rewards](https://medium.com/coinmonks/protocol-buyback-and-staking-rewards-the-640m-question-defi-keeps-dodging-6a8a74620225); [sky.money, stake SKY](https://sky.money/stake-sky)

## 6. UK spot liquidity reference (Kraken public API, 2026-12-05 02:40 UTC, single snapshot)

| Pair | Spread | L5 depth bid / ask | 24h volume | Order size at L5 ≥ 5× notional (reference) |
|---|---|---|---|---|
| SKY/USD | 20.0 bp | $1.1k / $5.1k | $0.66M | ≈ $0.2k |

- Listed on Kraken spot (`/0/public/AssetPairs`). **Whether it can be traded from a Kraken UK retail account: `[UNVERIFIED]`.** The public API does not show geographic restrictions. Check this in the Kraken UK app if Kraken is shortlisted.
- **Venue framing:** the system is **paper-only and venue-agnostic** (spec §2.1). Kraken is one candidate UK spot venue, not the selected venue. These figures show manual sizing capacity only. Gate G13 belongs to the 5m Reflex loop, which excludes this asset, so it does not apply here.
- Live UK retail execution would be **spot only**, because the FCA retail crypto-derivatives ban (PS20/10) rules out perps unless the operator holds Professional Client status.
- Book note: Too thin for meaningful size.
- A single snapshot taken during a crisis. Repeat over ≥ 7 days before relying on it.
- Source: https://api.kraken.com/0/public/Depth, /Ticker (fetched 2026-12-05 02:40 UTC)
