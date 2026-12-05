# 00 — Market Regime Report

**Data snapshot:** 2026-12-05 ~02:30 UTC (API pulls 02:29–02:34 UTC)
**Author role:** Brain (offline research). Not runtime config. Nothing here is a trade instruction.
**Classification:** **`crisis`**

> Every figure below cites its source and retrieval time. The current daily candle (opened 2026-12-05 00:00 UTC) is **partial**. Secondary-press figures are labelled as such. Anything not directly checked is marked `[UNVERIFIED]`.

---

## 1. Regime verdict

| Field | Value |
|---|---|
| Regime | **`crisis`** |
| Confidence in label | High. Every independent stress indicator below fires at once. |
| Runtime implication | Under the CLAUDE.md escalation rule (`regime == "crisis"` means block execution and log an escalation), **the Reflex/Risk layer must not open new positions while this label holds.** `research/finalists/` (BTC, ETH) holds the Phase 4a test targets for the 5m engine once the regime exits `crisis`. `research/watchlist/` holds manual-only altcoin theses that are excluded from the Reflex loop. Neither is an active entry. |

### Why `crisis` and not `high_vol`
`high_vol` describes elevated but orderly volatility. The current state also shows **disorderly liquidation, capital flight and contracting liquidity** together:

1. **Price shock.** BTC dropped from a 2026-12-02 close of 58,934.83 to an intraday low of **42,000.00** on 2026-12-04, about −28.7% in roughly 48h. Last print was 43,999.22 (partial candle). Total crypto market cap fell **−15.18% in 24h**, to $1.660T. *(Binance spot klines BTCUSDT 1d/4h; CoinGecko `/global`, updated 2026-12-05 02:22:48 UTC)*
2. **Implied-vol explosion.** Deribit BTC DVOL closed at 51.17 on 2026-12-02. It printed an intraday high of **139.31** on 2026-12-04 and sits at 102.4 now. *(Deribit `get_volatility_index_data`, daily resolution)*
3. **Sentiment capitulation.** Fear & Greed has read 6 to 19 for 10 straight days, with a low of **6** on 2026-12-04. Today's reading is 9. *(alternative.me `/fng`)*
4. **Liquidity contraction.** Total stablecoin supply fell **−$13.24B in 30d** and −$33.1B from its 2026-05-17 ATH of $313.79B. *(DefiLlama stablecoins)*
5. **DeFi deleveraging.** DeFi TVL is **$57.66B**, down from $84.36B 30 days ago (−31.6%). *(DefiLlama `/v2/historicalChainTvl`)*
6. **Structural break.** BTC is below its 20/50/200-day SMAs by 25% to 38%. 30-day realized vol is 69.2%, against 52.5% over 90 days. Secondary press reports BTC trading below its estimated realized price (about $52.5k to $52.9k) for the first time since early 2023. *(CryptoBriefing, 2026-12-04 13:19 EST. Secondary source, realized-price model not independently verified)*

---

## 2. BTC & ETH trend structure

Source: Binance spot daily klines (`/api/v3/klines`, 400 days to 2026-12-05 partial). SMAs are computed from closes.

| Metric | BTC/USDT | ETH/USDT | ETH/BTC |
|---|---|---|---|
| Last (partial 12-05) | 43,999.22 | 1,392.89 | 0.03167 |
| SMA20 / SMA50 / SMA200 | 58,868 / 69,945 / 70,924 | 1,667.5 / 2,012.4 / 2,083.4 | 0.0284 / 0.0287 / 0.0292 |
| 365d high (date) | 111,250.01 (2025-11-02) | 3,918.23 (2025-11-02) | 0.0369 (2025-12-10) |
| 365d low (date) | **42,000.00 (2026-12-04)** | **1,300.00 (2026-12-04)** | 0.0253 (2026-06-06) |
| Return 7d / 30d / 90d / 365d | −25.9% / −42.2% / −45.2% / −50.7% | −15.4% / −37.8% / −44.6% / −53.9% | +14.1% / +7.7% / +1.2% / −6.4% |
| Realized vol 30d / 90d (annualized) | 69.2% / 52.5% | 66.4% / 54.8% | 39.8% / 27.1% |

**Structure read:**
- **BTC.** It printed a lower high at about 87.4k (90d high) after the Sept–Oct 2026 rally to about 84–85k closes. It lost the 59–61k range that held from 2026-11-22 to 12-02, then capitulated in two 4h candles: 12-03 04:00–12:00 UTC fell from 59.4k to 50.9k, and 12-04 20:00 UTC fell from 48.8k to 42.0k on $2.22B of 4h quote volume. That is a primary downtrend with a capitulation leg, not a range.
- **ETH.** It is in the same downtrend in USD but is **outperforming BTC**. ETH/BTC jumped from 0.0279 to 0.0317 in three sessions and is now above its 20/50/200-day SMAs. This is consistent with the selloff narrative being **BTC-specific (quantum exposure of legacy BTC outputs)**. It is not a flight from crypto generally (see §6).

## 3. Dominance & composition

Source: CoinGecko `/global` (updated 2026-12-05 02:22:48 UTC).

| | Share of total cap |
|---|---|
| BTC | 53.35% |
| USDT | 10.33% |
| ETH | 10.19% |
| USDC | 4.09% |
| BNB / XRP / SOL | 3.38% / 2.76% / 1.99% |

Total market cap is $1.660T and 24h volume is $209.2B. Note that a tokenized RWA asset (`figr_heloc`, 1.74%) ranks in the top dominance set. It is RWA tokenization showing up in headline aggregates and does not reflect risk appetite.

## 4. Stablecoin supply & flows

Source: DefiLlama `stablecoincharts/all` and `/stablecoins` (retrieved 2026-12-05 02:30 UTC).

| Window | Total supply | Δ |
|---|---|---|
| Now (2026-12-05) | **$280.66B** | — |
| 7d ago | $283.08B | −$2.43B |
| 30d ago | $293.90B | **−$13.24B** |
| 90d ago | $301.34B | −$20.69B |
| 365d ago | $304.04B | −$23.38B |
| ATH (2026-05-17) | $313.79B | −$33.13B |

| Asset | Now | 30d ago | 30d Δ |
|---|---|---|---|
| USDT | $172.34B | $177.67B | −3.0% |
| USDC | $68.63B | $71.14B | −3.5% |
| USDe | $4.65B | $4.56B | +2.0% |
| **USDS (Sky)** | **$3.79B** | **$6.50B** | **−41.7%** |
| DAI | $3.62B | $3.92B | −7.7% |
| **USD1** | **$2.15B** | **$3.72B** | **−42.2%** |

**Read:** this is net redemption, meaning dry powder is leaving the system rather than waiting on the sidelines. The USDS and USD1 contractions are idiosyncratic and large (see `watchlist/SKY.md`).

## 5. Derivatives: funding, open interest, positioning

Sources: Binance USDⓈ-M futures `fundingRate`, `openInterestHist`, `globalLongShortAccountRatio` and `takerlongshortRatio`; Bybit v5 funding history; OKX v5 funding-rate history. Window is 2026-11-05 08:00 to 2026-12-05 00:00 UTC (90 × 8h periods).

| | BTC | ETH | SOL |
|---|---|---|---|
| Binance funding, 30d mean (per 8h) | 0.0049% | 0.0034% | 0.0015% |
| Binance funding, last | 0.0013% | 0.0077% | −0.0012% |
| Negative periods / 90 | 7 | 19 | 31 |
| Binance OI (coins) 11-06 → 12-05 | 94.2k → **116.5k (+23.7%)** | 2.32M → **2.75M (+18.4%)** | 9.08M → **10.61M (+16.8%)** |
| Binance OI (USD) 11-06 → 12-05 | $7.16B → $5.30B | $5.19B → $3.89B | $0.81B → $0.61B |

- **Bybit BTC:** 30d mean funding is 0.0038%. The last print is 0.0036%.
- **OKX BTC:** 30d mean realized funding is 0.0034%. The last print is **−0.0012%**, and 21 of 90 periods were negative.
- **Binance BTC positioning:** the global long/short *account* ratio is 3.33 (2026-12-05 00:00 UTC), down from about 4.2–4.4 during the crash. Accounts are still long-skewed. The taker buy/sell ratio has been below 1.0 in 8 of the last 10 four-hour windows, which means aggressive selling.

**Read:** OI measured in **coins rose sharply into the crash** while funding stayed flat to negative. New positions are therefore net short, or hedges. That is fuel for a violent short squeeze, and it is also consistent with continued directional shorting. Funding has **not** flipped deeply negative, so no clean capitulation-of-shorts signal exists yet.

**Liquidations:** CryptoBriefing reported ">$1.44B in BTC liquidations within 24h" (2026-12-04, window unstated). Longbridge relayed "$3.6B" market-wide (low reliability, AI-aggregated). Coinglass was not queried directly. **Liquidation totals: `[UNVERIFIED - REQUIRES LIVE FEED]`.**

## 6. Catalyst & narrative (2026-12-03 to 12-04)

Secondary press, read 2026-12-05. These are attributed claims, not verified facts:
- **Quantum / post-quantum fear** is the dominant narrative. Motley Fool (2026-12-04 17:45 EST) relays, citing Reuters, that the **Bank of England told lenders to adopt post-quantum cryptography "as soon as possible, rather than by 2035"**, and that **Standard Chartered cut its end-2026 BTC target to $60,000 from $100,000**, flagging about 2M BTC in older wallets. Every source reviewed states that **there is no public evidence Bitcoin's cryptography has been broken.**
- Motley Fool (2026-12-04 17:14 EST) also reports that Ethereum developers deprioritized an anti-censorship feature in the "Hegotá" upgrade in favour of quantum-resistant signatures. `[UNVERIFIED against Ethereum core-dev notes]`
- **Equity spillover:** the S&P 500 fell 1.5% and the Nasdaq 2.4% on 2026-12-04, alongside an AI-stock selloff. IBIT −7.15%, FBTC −7.03%, ETHA −4.77% that day. *(Motley Fool)*
- **ETF flows:** CryptoBriefing cites "$541M leaving on a single recent day" (date unstated). Cointelegraph (2026-11-04) reported $1.16B of net outflows over 4 sessions. **December ETF flow totals: `[UNVERIFIED - REQUIRES LIVE FEED]`** (Farside/SoSoValue not queried).
- Press says BTC broke $50k for the first time since **August 2024** (CryptoBriefing, Fool "Why Bitcoin Keeps Falling"). One Fool article says February 2024. The sources disagree.

**Narrative rotation (observed in data):**
- **Out of BTC beta, relatively.** ETH/BTC is up 14.1% over 7d.
- **Into revenue and buyback tokens, relatively.** HYPE is −31% over 30d against BTC at −42% and is still +70% over 1y (CoinGecko). Protocols with real fee capture are dropping less than zero-revenue L1s (see the screen in §8).
- **Hyperliquid HIP-3 (equity/commodity perps)** keeps gaining share. The Block (2026-11-13) reports Hyperliquid OI ahead of Bybit, Kraken and OKX, and Q3 revenue up 22% to $191M.

## 7. Macro liquidity

Primary: Federal Reserve press releases (retrieved 2026-12-05).
- **2026-09-16:** the FOMC **raised** the target range by 25bp to **3.75–4.00%** (12–0 vote). *(federalreserve.gov/newsevents/pressreleases/monetary20260916a.htm)*
- **2026-10-28:** **held** at 3.75–4.00%, by a **10–2 vote**. Cook and Hammack dissented **in favour of another 25bp hike**. The statement says only that the Committee "is continuing its policy of maintaining ample reserves". *(federalreserve.gov/newsevents/pressreleases/monetary20261028a.htm)*
- **Next FOMC:** 2026-12-08/09 per secondary press (Wealth Management, StockAnalysis). `[UNVERIFIED against the Fed calendar page]` This is a **dated binary macro event inside the next 5 days.**
- Background, from secondary sources: the Fed ended QT runoff in Dec 2025 and began reserve-management T-bill purchases. The current pace is `[UNVERIFIED]`.

**Read:** policy is in a **tightening bias** (a hike in Sept and hawkish dissents in Oct) while crypto-native liquidity (stablecoins) contracts. No macro liquidity tailwind exists.

## 8. Cross-sectional valuation screen (input to the manual watchlist)

DefiLlama `/overview/fees` (dataTypes `dailyFees`, `dailyRevenue`, `dailyHoldersRevenue`) aggregated to the parent protocol, joined to CoinGecko `/coins/markets` (2026-12-05 ~02:31 UTC). "Annualized" means the 30d total × 365/30. That is a naive extrapolation and **not a forecast**.

| Token | MCap | FDV | Holders rev 30d | Holders rev 1y | MCap / ann. holders rev | FDV / ann. holders rev | 30d px |
|---|---|---|---|---|---|---|---|
| AERO | $242M | $651M | $8.8M | $85M | 2.3× | 6.1× | −53% |
| SKY | $947M | $954M | $11.3M* | $58M | 6.9× | 6.9× | −40% |
| PUMP | $765M | $1,784M | $15.9M | $281M | 4.0× | 9.2× | −50% |
| JUP | $622M | $1,286M | $4.2M | $36M | 12.2× | 25.3× | −30% |
| HYPE | $13,737M | $54,906M | $90.0M | $698M | 12.5× | 50.2× | −31% |
| AAVE | $1,156M | $1,197M | $0 (DefiLlama tag) / rev $12.5M | rev $91M | 7.6× (on revenue) | — | −45% |
| CAKE | $442M | $457M | $2.0M | $35M | 18.1× | 18.5× | −40% |
| LIT | $502M | $1,973M | $4.4M | $38M | 9.4× | 37.2× | −41% |
| UNI | $2,248M | $3,279M | $7.0M | $69M | 26.2× | 38.3× | −53% |

\*SKY's 30d figure includes a one-time 5.25M USDS buyback (see `watchlist/SKY.md`). The 1y figure is the cleaner base.

**Excluded:** WLFI scored 2.1× MCap/revenue, but its price is −83% over 30d and −95% over 1y, its stablecoin USD1 supply is −42% over 30d, and it carries concentrated insider and political-counterparty risk. The token's value accrual and governance could not be verified to an acceptable standard.

**Manual watchlist (excluded from the 5m Reflex loop):** [HYPE](watchlist/HYPE.md), [AERO](watchlist/AERO.md), [SKY](watchlist/SKY.md), [PUMP](watchlist/PUMP.md), [AAVE](watchlist/AAVE.md), [JUP](watchlist/JUP.md).
**5m engine finalists (Phase 4a targets):** [BTC](finalists/BTC.md), [ETH](finalists/ETH.md).
**Watchlist (not written up):** CAKE, LIT (heavy FDV overhang: circulating supply about 25% of FDV), UNI, ETHFI.

---

## 9. Proposed regime-exit criteria (Brain proposal, NOT live config)

These are proposals for operator review and `candidates/`. They must not be wired into production without regression tests and approval.

Move from `crisis` to `high_vol` only when **all** of the following hold:
1. BTC DVOL (Deribit) closes below **75** for 3 consecutive daily candles.
2. Fear & Greed is ≥ **20** for 3 consecutive days.
3. The 7-day change in total stablecoin supply is **≥ 0** (DefiLlama).
4. BTC posts a daily close back above the **2026-12-03 close (52,853)**, which is the breakdown level.
5. Binance BTC 8h funding is not below −0.01% for more than 2 of the last 9 periods. This guards against a squeeze-and-fail.

Stay in `crisis` regardless of the above if a **dated macro binary** (FOMC 2026-12-08/09) falls within the next 24h.

## 10. Data gaps

- Liquidation totals (Coinglass): `[UNVERIFIED - REQUIRES LIVE FEED]`
- Spot ETF daily net flows (Farside/SoSoValue): `[UNVERIFIED - REQUIRES LIVE FEED]`
- Aggregate cross-exchange OI (Coinglass): Binance-only shown above
- Fed balance-sheet weekly H.4.1: not pulled `[UNVERIFIED]`

## Sources (retrieved 2026-12-05 02:29–02:40 UTC unless noted)

- CoinGecko API: `/api/v3/global`, `/api/v3/coins/markets` (pages 1–2), `/api/v3/coins/{id}`
- Binance: `api.binance.com/api/v3/klines` (BTCUSDT, ETHUSDT, ETHBTC; 1d, 4h); `fapi.binance.com/fapi/v1/fundingRate`, `/futures/data/openInterestHist`, `/futures/data/globalLongShortAccountRatio`, `/futures/data/takerlongshortRatio`
- Bybit: `api.bybit.com/v5/market/funding/history` (BTCUSDT)
- OKX: `www.okx.com/api/v5/public/funding-rate-history` (BTC-USDT-SWAP)
- Deribit: `www.deribit.com/api/v2/public/get_volatility_index_data` (BTC DVOL)
- alternative.me: `api.alternative.me/fng/`
- DefiLlama: `stablecoins.llama.fi/stablecoincharts/all`, `stablecoins.llama.fi/stablecoins`, `api.llama.fi/v2/historicalChainTvl`, `api.llama.fi/overview/fees`, `api.llama.fi/protocols`, `api.llama.fi/lite/protocols2`
- Federal Reserve: [FOMC statement 2026-10-28](https://www.federalreserve.gov/newsevents/pressreleases/monetary20261028a.htm); [FOMC statement 2026-09-16](https://federalreserve.gov/newsevents/pressreleases/monetary20260916a.htm)
- Secondary press (attributed claims only): [Motley Fool, Crypto Market Today Dec 4](https://www.fool.com/coverage/stock-market-today/2026/12/04/crypto-market-today-dec-4-bitcoin-crashes-below-usd50-000-for-the-first-time-since-2024-as-quantum-fears-deepen-crypto-winter/); [Motley Fool, Why Bitcoin Keeps Falling](https://www.fool.com/investing/2026/12/04/why-bitcoin-keeps-falling/); [CryptoBriefing, BTC below $50k](https://cryptobriefing.com/bitcoin-falls-below-50000-since-august-2024/); [CoinAlertNews, BTC below $45k](https://coinalertnews.com/news/2026/12/04/bitcoin-crashes-below-45000); [Longbridge, $3.6B liquidation (low reliability)](https://longbridge.com/en/news/307806724); [Cointelegraph, ETF outflows 2026-11-04](https://cointelegraph.com/news/bitcoin-etf-shed-1-16-billion-bitwise-short-term-risk-off); [The Block, Hyperliquid OI 2026-11-13](https://www.theblock.co/news/markets/2026-11-13-hyperliquid-leapfrogs-bybit-kraken-okx-open-interest-as-q3-positions-grow-440053)

## 11. Venue framing & universe (operator decisions, 2026-12-05)

- **Venue:** the system is **paper-only and venue-agnostic** (spec §2.1). No live venue is selected. Kraken data in this directory is reference market data from one candidate UK spot venue, not a venue choice.
- **Cost profiles:** Phase 4a benchmarks net expectancy under three profiles (spec §2.1, `config/cost_scenarios.toml`): **UK spot limit/maker** (`uk_spot_maker`), **UK spot market/taker** (`uk_spot_taker`) and **perps** (`perp_taker`).
- **Regulatory constraint:** the FCA retail crypto-derivatives ban (PS20/10, in force since 2021-01-06) means a UK retail account can only execute live on **spot**. The perp profile becomes a live option only if the operator holds **Professional Client** status (for example, Kraken's Elective Professional route). The perp benchmark stays as a comparison arm either way.
- **Universe:** the autonomous 5m Reflex engine is **BTC and ETH only** (spec §4.1: shared, anonymised calibration, G13 spread ≤ 3 bp). The six altcoin theses are in `watchlist/` as **manual Brain watchlist only**. Each altcoin file keeps a Kraken liquidity reference (section 6) as context for manual sizing.

**Measured fee inputs** (primary sources, fetched 2026-12-05):
- Kraken Pro spot, Tier 1 ($0+ 30d volume): **0.40% maker / 0.80% taker**. Tier 2 ($2.5K+): 0.30% / 0.60%. Tier 3 ($10K+, or $20K+ assets on platform): 0.22% / 0.38%. Sources: kraken.com/en-gb/pro/fees and the Kraken blog post of 2026-07-09.
- Kraken Futures, Tier 1: 0.02% maker / 0.05% taker. Hyperliquid perps, base tier: 0.015% maker / 0.045% taker. Sources: same Kraken page; hyperliquid.gitbook.io/hyperliquid-docs/trading/fees.

**Implication:** at entry-tier spot fees, the spec §2.3 5m bracket has `b < 1` in most volatility states. See the cost table in `finalists/BTC.md` §4.

**BTC/ETH spot book (Kraken, 2026-12-05 03:01 UTC, single snapshot):**

| Pair | Spread | Passes G13 spread test (≤ 3 bp)? |
|---|---|---|
| BTC/USD | 2.73 bp | Yes |
| ETH/USD | 2.23 bp | Yes |
| BTC/GBP | 15.27 bp | No |
| ETH/GBP | 15.68 bp | No |

Only the USD-quoted books pass. GBP-quoted books do not, so a UK spot deployment would need to fund in USD, or a G13 recalibration would be needed.
