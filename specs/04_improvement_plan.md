# 04 — Improvement Plan (from the "grok-bot.prompt" pages 1–2)

Status: **PROPOSAL, awaiting operator approval** (Gate 1-style; nothing here is built yet).
Source: two published prompt pages ("AI trading desk 24/7", pages 1/10 and 2/10), read 2026-12-06.
Every number in those pages is labelled by its author as a *worked example / simulated*. None of it is treated
as market data here. Where this plan names a threshold, it is `[DEFAULT]` until evidence or the operator sets it.

---

## 0. Gap analysis: what the pages ask for vs what this repo already has

Most of the pages' safety architecture already exists here, often stricter. The value of the pages is in
four ideas the repo does **not** yet implement: (a) a small, boring, fitted model as the honest benchmark,
(b) testing each feature alone for a stable link to the outcome, (c) measuring edge decay live and shrinking /
switching off a dead model automatically, (d) a published leak checklist run on every new model.

| Page idea | Repo today | Verdict |
|---|---|---|
| Barrier label: "which is touched first: TP, stop or time limit" | `src/backtest/bracket_labeler.py`, shadow labels on every directional decision (`trader/loop.py`) | **Have.** Nothing to do. |
| Check confidence: "says 70, hits 54" → shrink size | Isotonic `p_cal` + shrink to prior (`risk/calibration.py`, `review/calibrate_fit.py`), nightly Brier + reliability bins | **Have**; add ECE + calibration slope to the report (W3). |
| EV = p·payoff − (1−p) − costs | Kelly with `b` net of round-trip costs + 3 pt edge buffer (spec 01 §2.4) | **Have.** |
| Risk Governor vetoes anything; one switch stops everything | Gates G0–G13, L8 ladder, kill switch, mode machine | **Have.** |
| Idempotent executor: place / cancel / reconcile / retry / log | `execution/order_manager.py`, `reconcile.py`, journal | **Have.** |
| Synced UTC clock, alert if drift > 1 s | Preflight + `clock_monitor.py` at 500 ms (stricter) | **Have.** |
| Paper first; live only on explicit command | `EXECUTION_MODE=paper`, live exits code 3 | **Have.** |
| **Small models first (logistic / boosted trees) output p_win + size hint** | Only Jev, a hand-written rule arm and a random arm | **GAP → W2.** |
| **Each feature tested alone; keeps a place only if its link is stable across months and coins** | Snapshot features chosen a priori | **GAP → W1.** |
| **Live hit rate in rolling windows; below the line → shrink; N weeks below → switch off** | Nightly calibration refit only; no live decay breaker | **GAP → W3.** |
| **New model runs on PAPER for 2 weeks before it counts; retrain on a fixed cadence, never mid-trade** | Candidates promoted manually with no shadow period | **GAP → W3.** |
| **Leak checklist on every new model** (future data, entry at the signal candle's own close, dead coins, scaling fitted on all history, tuned on test slice) | Causal guard + lookahead property tests + 30 % chronological holdout | **Partial → W4.** Two holes: paper fills are instant (no latency), and the nightly loop re-uses the same holdout every night. |
| Phone alerts and `/kill` | Outbound webhook alerts on unit failure (`deploy/ubuntu/ta_alert.py`) | **Partial → W5.** |
| 10-minute daily report | Nightly markdown report in `reports/` | **Partial → W5** (push a digest). |
| 6 engines: trend, mean-rev, news, pairs, funding carry, on-chain | One directional engine | **Mostly rejected (§3)**; mean-rev long-only deferred to W6. |
| Universe: top 150 coins, 5 venues, Solana hot wallet | BTC, ETH; venue-agnostic paper | **Rejected for now (§3).** |
| Keys: trade-only, withdrawals OFF, IP-locked, rotate 30 d | No live adapter yet | **Adopt as live-gate invariant (W7)**, no code now. |

**The pages' most important sentence for this project** is "the money comes from sizing, costs and discipline,
not from a magic signal." The Gate 4 run already showed that on `uk_spot_market` the round trip (~160 bp) is
larger than the 84 bp take-profit, so a winning trade still loses money. That has to be fixed before any
signal work matters. Hence W0.

---

## 1. Workstreams (in priority order; each one goes through the 6-phase gates on its own)

### W0 — Cost-feasible trade structure (BLOCKS everything; offline; no Jev calls)

*Problem.* The current bracket (stop 1.5×ATR14(5m) clipped to 25–250 bp, TP 2×, 1 h horizon) cannot clear UK spot
costs. The pages' worked example (+2 % / −1 % / 4 h) is roughly 2–3× wider than a typical current bracket
(~84 bp / ~42 bp) and holds 4× longer. Even that fails at a 160 bp taker round trip (net win 40 bp vs net loss 260 bp, `b ≈ 0.15`), so the grid must
include maker entries and longer horizons.

*Build.* `src/backtest/structure_grid.py` (offline only, import-boundary tested):
- Inputs: Binance spot 5 m klines via `marketdata/binance_history.py` (checksum-verified, ≥ 2 years, BTC + ETH),
  plus each cost profile in `config/cost_profiles.toml`.
- For a grid of `stop ∈ {50…400 bp}`, `tp/stop ∈ {1.5, 2, 3}`, `horizon ∈ {1 h, 4 h, 12 h, 24 h}`, and entry
  liquidity maker/taker, compute with `bracket_labeler`:
  - the **unconditional** base rate of TP-first for a random entry (long only and both sides);
  - net payoff `b` and breakeven `p_be` after costs;
  - the required lift `p_be + 0.03 − base_rate`. This is how much edge a signal must add.
- Output `reports/w0_structure_grid.md`: the cells where the required lift is ≤ ~5 points are the only
  structures worth testing a signal on.

*Acceptance.* Report regenerates bit-identically from the same inputs; a unit test pins `p_be` for a hand-worked
cell. *Decision for operator:* pick one structure, which becomes a `config/strategy.toml` **candidate** (horizon
change touches `StrategyConfig` validators and the wake-up cadence; may move the decision clock from 5 m to 1 h, as
spec 01 §2.1 option A already predicted).

### W1 — Feature study: "each feature tested alone"

*Build.* `src/review/feature_ic.py` (offline):
- For every model-visible snapshot key (spec 01 §4.1), compute Spearman rank correlation with (i) the next-horizon
  log return and (ii) the W0 bracket label, **per calendar month and per symbol**.
- Report mean IC, IC t-stat across months, sign stability (% of months with the majority sign), and BTC/ETH
  agreement. Flag features whose sign flips across months.
- Data split: candle-only features over full Binance history; flow/funding features only over recorder data
  (L2 history isn't free; spec 01 §9 item 17), and the report states the sample length per feature.

*Use.* Not to add features. To **prune**: any key with unstable sign or |IC| indistinguishable from zero is a
candidate for removal from `snap/1`, which also returns token budget. Suspects named by the pages and by spec 01
§2.2: `sess` / weekday (expected to fade), `obi_l5` at a 5 m+ horizon (expected to be noise).

*Acceptance.* Report + a test that IC on a synthetic series with a planted signal is recovered and on shuffled
labels is ~0. Snapshot changes go through a `snap/2` contract bump, never an in-place edit.

### W2 — A small, boring fitted model as the honest benchmark arm

*Why.* Spec 01 §9 item 3 calls "does Jev have edge on numeric features?" the project's largest assumption.
Today Jev is judged against a hand-written rule and a random arm. That is a low bar. The pages' recommended
baseline (logistic regression on a few honest features) is the bar Jev must clear to justify its place.

*Build.*
- `src/backtest/logit_fit.py` (offline; numpy, already a dependency): L2-regularised logistic regression on the
  W1-surviving features → P(TP-first) under the W0 structure. Standardisation parameters fitted on the
  **training slice only** and stored in the artifact.
- Artifact `config/models/logit/<date>.json` (coefficients, scaler, feature list, training window, hash),
  activated only via `candidates/`.
- `src/reflex/logit_arm.py`: a `ReflexClient` implementation for **replay only** (pure dot product, deterministic).
  Gate G2 keeps admitting only `source == "jev"` live; this does not change the Reflex architecture.
- Add the arm to `backtest/arms.py` so the Gate 4a edge report shows `jev` vs `logit` vs `rule` vs `random`
  under each cost profile, with bootstrap CIs.
- Walk-forward evaluation: rolling train window, 1-horizon purge + embargo between train and test (labels
  overlap), refit every 7 days in the simulation, never mid-trade.

*Acceptance.* Leak harness (W4) passes on the arm; replay is reproducible from the artifact alone.
*Decision for operator (after evidence, not now):* if `logit` ≥ `jev` net of costs, the honest options are
(a) use the fitted model's p_win as the sizing/edge input with Jev only as a regime/toxicity veto, or (b) drop
Jev. Either is a spec change through the gates. CLAUDE.md currently names Jev as the Reflex, so this plan does
not pre-empt that decision.

### W3 — Edge-decay governor and model lifecycle

*Build.*
1. **Rolling edge monitor** (`src/risk/edge_decay.py`, deterministic, code-owned):
   - Inputs: resolved shadow labels for the live source over rolling windows (e.g. last 100 independent
     outcomes, one per symbol per horizon, as the nightly loop already does).
   - The "retrain line" is **not 50 %**: with asymmetric brackets it is `p_be(b) + edge_buffer` from §2.4.
     The pages' chart (line at ~52.5 %) implicitly assumes symmetric payoff.
   - Below the line → `kelly_multiplier` steps to the STEP_DOWN value (0.125) for that source.
   - Below for `[14 days]` → source **disabled** (all its decisions map to hold) + CRITICAL escalation.
   - Tighten-only: it can reduce risk automatically (like the L8 ladder); **re-enabling needs the operator**.
     Thresholds live in `RiskLimits` with locked validators.
2. **Shadow period for any new artifact** (calibration map, logit model, threshold change): the trader loads it
   in shadow, computes its `p_cal` / decisions side by side and journals them, but sizes with the active one.
   An artifact becomes promotable only after `[14 days]` of shadow with ≥ N independent outcomes and a
   non-worse Brier than the active artifact on that window.
3. **Per-source kill flags** in the risk engine so the governor or operator can switch any model off without a
   restart.
4. **Report additions:** ECE, calibration slope/intercept, and a rolling hit-rate vs `p_be` chart in the
   nightly report and dashboard.

*Acceptance.* Unit tests: a synthetic decaying hit-rate stream trips step-down then disable at the right
outcome counts; re-enable without the operator flag is impossible; the monitor never raises the multiplier.

### W4 — Leak checklist harness (run on every new model before it sees PAPER)

`tests/leak/` + `src/backtest/leak_checks.py`, one check per item on the pages' list:

| Leak | Check |
|---|---|
| Feature uses future data | Existing `CausalGuard` + lookahead property tests, extended to the logit feature pipeline. |
| Entry at the signal candle's own close | Assert the fill timestamp is > decision timestamp + latency. **Fix the paper simulator** to apply its configured 250 ms latency and fill at the first book update after it (Gate 4 report: fills are currently instant, which flatters `uk_spot_limit`). |
| Dead / delisted coins left out | Only BTC/ETH today, so N/A; becomes a hard requirement in any universe expansion (point-in-time universe list). |
| Scaling fitted on the whole history | Artifact must carry a scaler fitted window ⊆ training window; test fails otherwise. |
| Settings tuned on the test slice | **Nightly loop re-uses the same 30 % holdout every night**, so over weeks it is tuned on it. Add a **sealed final test window** that the nightly loop can never read, and a trial counter: every proposal records how many configurations were tried, and the report applies a multiple-testing haircut (e.g. deflated Sharpe / Bonferroni on the gate CI). |

### W5 — Operator ops: phone kill and daily digest

- **Trip-only remote kill.** A small listener (separate systemd unit) subscribed to a private ntfy topic or a
  Telegram bot with a chat-id allowlist and a shared secret. It can **only create** the kill-switch file. It cannot
  clear it, change config or place orders. A compromised channel can therefore only stop trading.
  Clearing stays local and manual. Tests: a trip arrives → file exists → G0 blocks; any other command is ignored
  and logged.
- **Daily digest push** (after the nightly review): equity, DD tier, trades, gate pass rate, top block reasons,
  Brier/ECE, edge-monitor status, recorder gaps. One message you can read in 10 minutes or less. Reuses the
  `ta_alert.py` transport; no secrets in the body.

### W6 — Deferred until W0–W3 show a net-positive edge

- **Deterministic regime cross-check** (trend / range / storm from `rv_ratio`, EMA slope, `range_pctl_30d`; an HMM
  only if the simple version is insufficient). Disagreement with Jev's regime is logged, and `storm` vetoes entries.
- **Second engine: mean reversion, long-only spot** (fade stretched-down moves within a range regime). It is the
  only one of the pages' extra engines compatible with L1 (UK spot, long/flat). It would ship as its own arm and go
  through W0/W2/W4 before paper.

### W7 — Live-gate invariants to add to the spec now (no code until a venue is chosen)

- Preflight must query the venue API-key permissions and **refuse to start if withdraw is enabled** or if the key is
  not IP-restricted (where the venue exposes this).
- Key rotation ≤ 30 days, enforced by a key-age check in preflight (WARN at 25 d, REFUSE at 31 d).
- Per-venue exposure cap (pages: 25 % of equity) as a `RiskLimits` field, relevant once more than one venue exists.

---

## 2. Settings the pages suggest that differ from ours (operator decisions)

| Setting | Pages | Repo | Recommendation |
|---|---|---|---|
| Risk per trade | 0.5 % | 0.5 % | Same. |
| Daily loss pause | 1.5 % | 3 % halt, 2 % caution | Consider 2 % halt / 1.5 % caution for the first live month. Your call; it is a locked validator change. |
| Model retrain | every 7 days | nightly calibration candidate | Keep nightly *analysis*, but cap *promotion* to weekly + 14-day shadow (W3). |
| Max per venue | 25 % equity | n/a | Add when a second venue exists (W7). |
| Universe | top 150 | BTC, ETH | Keep BTC/ETH (§3). |

## 3. Explicitly not adopted, and why

- **Perps, funding carry, basis arbitrage, pairs (need shorting or derivatives):** L1 / FCA retail derivatives ban
  (spec 01 §2.1). Funding and OI stay as **read-only features**.
- **Top-150 universe:** UK spot round-trip costs already break BTC/ETH brackets (W0). Smaller coins have wider
  spreads and need a point-in-time universe to avoid survivorship bias. Revisit only via `research/watchlist/`
  candidates after a proven edge.
- **News / LLM reading posts (Grok):** an LLM news reader on the hot path breaks the Brain/Reflex separation and the
  <400-token typed-state contract. A news *score* could only enter as a deterministic, timestamped feature from an
  offline Brain job, and only if W1 shows it is stable. It is not worth building before W0–W2.
- **On-chain pools, new listings, Solana hot wallet:** new venue class, custody risk, and spec 01 §2.1 says no
  live venue work until the operator chooses one.
- **"Supervisor LLM tunes settings inside bounds":** the repo's rule is stricter and should stay: tuning only via
  `candidates/` + regression + operator approval.

## 4. Proposed order and gates

1. **W0** (structure grid) → operator picks a structure.
2. **W4 latency fix + sealed test window**, because W1/W2 results are not trustworthy without them.
3. **W1** feature study → `snap/2` proposal.
4. **W2** logit arm → Gate 4a edge report with four arms on ≥ 30 days of recorder data.
5. **W3** edge-decay governor + shadow lifecycle (needed before any live gate regardless of which model wins).
6. **W5** phone kill + digest (independent; can run in parallel with 3–5).
7. **W6/W7** only after the Gate 4a report shows a net-positive edge.

Each item follows Spec → Architecture → Plan → Test-first → Adversarial review → Ship, stopping at every gate.
