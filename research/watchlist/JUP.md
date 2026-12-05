# JUP — Jupiter

> **MANUAL BRAIN WATCHLIST ONLY. EXCLUDED FROM THE 5m REFLEX LOOP** (operator decision, 2026-12-05).
> The autonomous engine is scoped to BTC and ETH (spec §4.1: shared calibration, spread ≤ 3 bp). Nothing in this file is a Reflex input, a `candidates/` proposal or an order.
> Any position in this asset is a discretionary, operator-placed spot trade, outside the automated risk engine.

**Snapshot:** 2026-12-05 ~02:34 UTC · **Regime context:** `crisis`. **No entry while the regime is `crisis`.**
**Thesis in one line:** the dominant Solana aggregator and perps venue trades at 7.2× trailing revenue after a **"Net-Zero Emissions" governance pivot** (Feb 2026) that reportedly cut the scheduled unlock pipeline by about 87%. Perp funding is persistently negative while OI rises, so the shorts are crowded.

---

## 1. Tokenomics & value accrual

| Metric | Value | Source |
|---|---|---|
| Price | $0.18596 | CoinGecko `/coins/jupiter-exchange-solana`, 02:33:57 UTC |
| Circulating / total / max supply | 3.319B / 6.861B / 10.000B (**48.4%** of total; 33.2% of max) | CoinGecko |
| Market cap / FDV (on total) | $617.5M / $1,276.4M | CoinGecko |
| ATH / ATL | $2.00 (2024-01-31) / **$0.1358 (2026-02-12)** | CoinGecko |
| Fees 30d / 1y | $24.0M / $261M (Perps $15.7M, Lend $3.5M, JupSOL $1.6M, Aggregator $1.2M over 30d) | DefiLlama (parent#jupiter) |
| Revenue 30d / prior 30d / 1y | $7.1M / $6.6M (+8%) / **$86M** | DefiLlama |
| Holders revenue 30d / prior 30d / 1y | $4.2M / $1.6M / $36M | DefiLlama |
| MCap / 1y revenue | **7.2×** | derived |
| MCap / 1y holders revenue | 17.2× (30d annualized: 12.2×) | derived |
| TVL | $1.306B (30d ago $1.660B; 90d $1.847B; 1y $2.124B; peak $3.670B on 2025-09-13) | DefiLlama `/protocol/jupiter` |
| Borrowed (Jupiter Lend) | $843.4M | DefiLlama |
| Active users / top-holder concentration | `[UNVERIFIED]` | — |

**How value accrues:**
- About 50% of protocol fees are reportedly routed to open-market JUP buybacks (the "Litterbox"). Purchased JUP is held or reallocated by DAO vote. Reports conflict on whether about 130M JUP was **burned** in Nov 2025: `[UNVERIFIED]`.
- **Net-Zero Emissions proposal passed on 2026-02-22 (about 75% approval).** The aim is JUP emissions of roughly zero for the foreseeable future. The 700M JUP planned for "Jupuary 2026" was returned to a community cold multisig (another source says it was cut to 200M, a conflict). The team receives balance-sheet-backed **JUP credits** instead of direct emissions, and Jupiter absorbs team token sales. Unlock tracker data reportedly fell from **1,042M to 131M** scheduled tokens after the vote (Unlocks/Tokenomist insights). *(Secondary sources. Official forum not fetched.)*

## 2. Catalysts vs speculation

**Confirmed / dated**
- Net-Zero Emissions in force since 2026-02-22 (secondary, multi-source).
- Holders revenue is up 159% month over month on DefiLlama ($1.6M to $4.2M), which is consistent with stepped-up buyback flow.

**Speculation / unconfirmed**
- A future DAO vote to burn Litterbox holdings or release the 700M multisig tokens. Either direction is possible: a burn is bullish, a release is dilutive.
- Jupiter Lend / JupUSD / Prediction markets scaling. Early, and size `[UNVERIFIED]`.

## 3. Aggressive bear case

1. **Overhang is not gone, only parked.** 6.86B total supply against 3.32B circulating. 700M tokens sit in a multisig that a single DAO vote can release. "Team credits" are a balance-sheet liability that could later be settled in JUP.
2. **Solana beta.** SOL is −43% over 30d and −61% over 1y, and Solana DEX/perp activity is cyclical. Perps are 65% of fees, and fees depend on leverage demand, which shrinks after liquidation cascades.
3. **Perp competition.** Hyperliquid (about $118M in fees over 30d against Jupiter Perps' $15.7M), Drift and Lighter. Jupiter Perps is an LP-counterparty (JLP) model, which exposes it to trader-PnL risk during trending moves.
4. **Aggregator commoditization.** Aggregator fees are only $1.2M over 30d. Routing margins have converged toward zero (OKX, Titan and others).
5. **Persistent informed shorting.** Binance funding was negative in **68 of 90** periods, with OI in coins up 21% (43.3M → 52.4M). The market is betting on further dilution or decline.
6. **Downtrend since ATH.** −90.7% from ATH, with lower highs since 2025-07 ($0.6248 Binance high).

## 4. Hard invalidation

- **Price:** a daily close below **$0.134** (under the 2026 ATL of $0.1358 on 2026-02-12, CoinGecko, and the Feb 2026 Binance low of 0.1350).
- **On-chain:** TVL below **$1.0B**, or 30d revenue below **$4.0M** (DefiLlama).
- **Event:** a DAO vote releasing the 700M multisig tokens or reinstating emissions, or a suspension of buybacks.

## 5. Manual trade plan (watchlist reference. Not a Reflex input, not a `candidates/` proposal)

| Field | Value |
|---|---|
| Regime filter | `mean_reverting` or `trending`. Block on `crisis` and `high_vol` (RV30 118%). |
| Squeeze flag | Persistent negative funding plus rising OI is a squeeze-candidate feature. Log it for Brain review. It is **not** an entry trigger. |
| Reference entry | $0.18596 (snapshot. **Not an order.**) |
| Invalidation stop | **$0.134** daily close |
| Base target | $0.2336 (SMA20, ≈ SMA200 0.2332), which gives `b` = (0.2336 − 0.18596) / (0.18596 − 0.134) = **0.92** |
| Stretch target | $0.2550 (SMA50), which gives `b` = **1.33** |
| Note | **Fails asymmetry at the current price** (the stop is wide, about 28% away). Becomes viable nearer $0.15. |

### Market structure at snapshot (Binance USDⓈ-M perp JUPUSDT)
SMA20 0.2336 · SMA50 0.2550 · SMA200 0.2332 · 30d range 0.1780–0.2731 · RV30 118% · funding 30d mean −0.0054%/8h (68/90 negative) · OI 43.3M → 52.4M JUP (about $10M).

## Sources
- CoinGecko API `/coins/jupiter-exchange-solana` (2026-12-05 02:33 UTC); DefiLlama `/overview/fees`, `/protocol/jupiter`; Binance futures klines/funding/OI
- [NCFA Canada, Net-Zero Emissions vote](https://ncfacanada.org/jupiter-dao-vote-targets-net-zero-emissions/); [Unlocks insights, JUP point-in-time data](https://insights.unlocks.app/jupiter-planned-its-2026-airdrop-three-ways-todays-chart-shows-only-the-last-one/); [RootData, 700M JUP to treasury](https://www.rootdata.com/news/550254); [bit.fan, 700M at stake](https://www.bit.fan/en/news/list/jupiterdao-opens-pivotal-vote-on-jup-emissions-with-700m-tokens-at-stake-2c57d76a-keyName-9851c604); [Caper wiki, Jupiter DAO](https://caper.network/wiki/daos/dexs/jupiter)

## 6. UK spot liquidity reference (Kraken public API, 2026-12-05 02:40 UTC, single snapshot)

| Pair | Spread | L5 depth bid / ask | 24h volume | Order size at L5 ≥ 5× notional (reference) |
|---|---|---|---|---|
| JUP/USD | 28.8 bp | $0.5k / $3.3k | $0.70M | ≈ $0.1k |

- Listed on Kraken spot (`/0/public/AssetPairs`). **Whether it can be traded from a Kraken UK retail account: `[UNVERIFIED]`.** The public API does not show geographic restrictions. Check this in the Kraken UK app if Kraken is shortlisted.
- **Venue framing:** the system is **paper-only and venue-agnostic** (spec §2.1). Kraken is one candidate UK spot venue, not the selected venue. These figures show manual sizing capacity only. Gate G13 belongs to the 5m Reflex loop, which excludes this asset, so it does not apply here.
- Live UK retail execution would be **spot only**, because the FCA retail crypto-derivatives ban (PS20/10) rules out perps unless the operator holds Professional Client status.
- Book note: Thinnest book of the six. Manual size would be very small.
- A single snapshot taken during a crisis. Repeat over ≥ 7 days before relying on it.
- Source: https://api.kraken.com/0/public/Depth, /Ticker (fetched 2026-12-05 02:40 UTC)
