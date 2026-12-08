# W3 — Edge-Decay Governor & Model Lifecycle: Specification (Phase 1)

Status: **APPROVED at Gate 1 (2026-12-07)**. Open operator decisions (§8) take the proposed defaults until the operator overrides them. Nothing here is built.
Parent: `specs/04_improvement_plan.md` §1 W3. Every threshold marked `[DEFAULT]` stays a default until the operator
sets it or evidence justifies it. No market data, prices or SDK APIs are used or invented in this document.

## 0. Why, and what changed since spec 04

- W0–W0d (`specs/05`–`08`) found **no bracket structure that beats buy-and-hold** at retail costs. R1 (`specs/10`,
  `11`: daily long/flat trend filters) is running now. So we do not yet know which source will be live: Jev, a fitted
  model (W2), or a daily rule (R1).
- W3 is therefore **strategy-agnostic**. It consumes "resolved independent outcomes per source" and knows nothing
  about how a source decides. It is a **precondition for any live gate, whichever source wins** (spec 04 §4 item 5).
- Honest limit: a governor needs outcomes. A 5 m source with a 1 h label horizon produces enough in days. A daily rule
  with a few position changes per year may need **years** to reach the minimum sample (§2.5). For such sources the
  governor is a slow backstop, and the L8 ladder (`src/risk/circuit_breakers.py`) stays the primary protection.

## 1. Existing code this builds on (verified by reading, 2026-12-07)

| Fact | Where |
|---|---|
| Shadow labels on every directional decision, journaled with `origin=f"shadow:{d.source}"` | `src/trader/loop.py` `_queue_label` / `_resolve_labels` (l. 304–333) |
| Outcome row: `decision_id, symbol, as_of_ts, side, p_dir, regime, label, r_multiple, origin` | `src/common/journal.py` `outcomes` table |
| R unit = stop + cost; stop = −1 R, TP = b, time exit = net/unit; same-bar → loss | `src/backtest/bracket_labeler.py` |
| Independent outcomes = one per symbol per label horizon | `src/review/nightly_postmortem.py` `independent()` (l. 98) |
| `breakeven_p(b) = 1/(1+b)`; G11 rejects `p_cal < p_be + edge_buffer` | `src/risk/kelly.py` l. 18, 62 |
| L8 `STEP_DOWN` → Kelly 0.125 **and** caps × `step_down_cap_factor` | `src/risk/limits.py` `effective_limits` |
| G2 checks `decision.source in allowed_sources`; LIVE only `{"jev"}` | `src/risk/gates.py` l. 63; `src/risk/engine.py` l. 65 |
| `RiskLimits` with locked validators; `edge_buffer` is only `ge=0.0` | `specs/schemas.py` l. 487–534 |
| Candidates are create-only flat files; config/ is never written by review | `src/review/candidates.py` |
| Nightly Brier, reliability bins, 30 % chronological holdout | `src/review/nightly_postmortem.py`, `src/review/brier.py` |

Note from spec 01 §2.4: **the 0.5 % risk cap binds almost always**, so halving only the Kelly multiplier would often
change nothing. W3 step-down therefore reuses the full L8 `STEP_DOWN` limits (Kelly **and** caps), see §2.3.

## 2. Rolling edge monitor — `src/risk/edge_decay.py` (pure, deterministic, code-owned)

### 2.1 Inputs
- `EdgeOutcome(source: str, symbol: str, as_of_ts, resolved_ts, label: int, r_multiple: float, signal_eligible: bool)`.
  Built only from code-computed fields (label, R). **No model output** (p_dir, confidence) enters the edge test.
- Bracket sources: from `outcomes` rows with `origin == "shadow:<source>"`, made independent with `independent()`.
  `independent()` moves to `src/common/outcomes.py` so `src/risk` never imports `src/review`. The nightly job imports it from there.
- `signal_eligible` (new outcomes column): the decision would have passed the source's **signal** gates (G3–G8 for
  Jev) evaluated by a new pure `gates.signal_eligible(decision, limits)`, regardless of state gates (G0, G2, G9–G13). The
  monitor uses eligible outcomes, i.e. the decisions that would actually trade. The report shows all outcomes too.
- Non-bracket sources (e.g. an R1 daily rule): one outcome per **completed long episode** (entry → exit), `label = net
  return > 0`, `r_multiple = net return / unit`. Any fixed unit works because `b̂` below is a ratio and does not depend on scale.

### 2.2 Window and retrain line
- Window = the last `edge_window_n` eligible independent outcomes for the source, resolved at or before the evaluation time,
  and no older than `edge_window_max_days`.
- Realised payoff: `b̂ = mean(R | label=1) / mean(|R| | label=0)` over the window. `line = breakeven_p(b̂) + edge_buffer`
  (existing `kelly.breakeven_p`, existing `RiskLimits.edge_buffer`). **Not 50 %.** With `k` wins in `n`:
  `p̂ = k/n`. `p̂ > breakeven_p(b̂)` is algebraically the same as mean R > 0, so the line is "expectancy ≥ buffer".
- If the window has no wins or no losses, `b̂` is undefined → state `INSUFFICIENT` (no wins at n ≥ min → treated as below).

### 2.3 States, rule, actions (tighten-only)
States per source: `UNPROVEN` (n < `edge_min_n`) → `NORMAL` → `STEP_DOWN` → `DISABLED`. Automatic moves go **only to
the right**. A source cannot leave `UNPROVEN` for a laxer state, because none exists.

| Rule (evaluated on each newly resolved outcome and at each 00:00 UTC) | Action |
|---|---|
| `n ≥ edge_min_n` and Wilson one-sided **upper** bound `UCB(p̂, n, edge_z) < line` | → `STEP_DOWN`: sizing for this source uses `effective_limits(limits, DrawdownTier.STEP_DOWN)`; `Escalate("edge_step_down", WARN)` |
| In `STEP_DOWN` and `edge_disable_days` **consecutive** 00:00 UTC evaluations still below (`UCB < line`) | → `DISABLED`: all its decisions blocked at G2 (= hold); `Escalate("edge_disabled", CRITICAL)` |
| Any state, `n ≥ edge_min_n` and `UCB(p̂, n, edge_disable_z) < breakeven_p(b̂)` (confidently negative expectancy) | → `DISABLED` immediately; CRITICAL |

- Anti-flapping comes from three things: the confidence bound (not the point estimate), the `edge_min_n` floor, and the
  ratchet (no auto-clear). The consecutive-day counter resets when the day-end evaluation is not below. A reset never relaxes the state.
- Composition with L8: the source's limits = field-wise `min(effective_limits(limits, dd.tier), edge_limits(state))`.
  `min` cannot loosen anything by construction (property test).
- **Re-enable is operator-only**, through `python -m src.risk.edge_ctl ack --source S --to {step_down|normal} --reason "..."`
  (writes `data/edge_flags/S.ack.json`, which the trader reads on its heartbeat). It succeeds only one step at a time
  (`DISABLED → STEP_DOWN → NORMAL`), only if the current window has `n ≥ edge_min_n` and `p̂ ≥ line`, and is journaled
  either way (`edge_reenabled` / `edge_reenable_refused`), like `DrawdownMonitor.acknowledge_reduce_only`. Disabled sources
  keep producing shadow labels (`_queue_label` runs before authorization, `loop.py` l. 377), so evidence keeps accruing.
- State is a pure fold over journaled outcomes + journaled acks + limits. On restart it is **recomputed from the
  journal**. It is never read from a mutable file. A replay of the same journal gives the same state (test).

### 2.4 Plug-in points (no model output can relax a limit)
- `RiskEngine.__init__` gains `edge: EdgeGovernor` and `flags: SourceFlags`. `_sizing` passes the combined limits from
  §2.3. `GateContext` gains `blocked_sources: Mapping[str, ReasonCode]`.
- New reason codes, checked inside G2 right after the `allowed_sources` check: `G2_SOURCE_DISABLED` (governor) and
  `G2_SOURCE_KILLED` (operator flag, §4). `allowed_sources` and the LIVE `{"jev"}` lock (`engine.py` l. 65) are unchanged.
  Making a fitted model or R1 rule live is a separate spec change (spec 04 W2 decision).
- The governor reads `decision.source` only as a lookup key, and the key set is a closed `Literal` (`schemas.py` l. 354).
  An unknown source counts as `DISABLED` (fail closed). The governor exposes no setter that raises a multiplier
  (API + AST test).
- LIVE preflight (`src/trader/preflight.py`): refuse to start if any allowed source is `UNPROVEN`, `STEP_DOWN` or
  `DISABLED` (see open decision 4).

### 2.5 New `RiskLimits` fields (`specs/schemas.py`) — locked envelopes forbid loosening
| Field | Default | Envelope (validator) | Note |
|---|---|---|---|
| `edge_window_n` | 100 [DEFAULT] | `ge=30, le=500` | outcomes in window |
| `edge_min_n` | 50 [DEFAULT] | `ge=30`; `≤ edge_window_n` | evidence floor; never relaxed for slow sources |
| `edge_window_max_days` | 90 [DEFAULT] | `ge=7, le=1095` | daily sources need the long end |
| `edge_z` | 1.0 [DEFAULT] (≈84 % one-sided) | `ge=0.0, le=1.645` | higher z = laxer, so capped |
| `edge_disable_z` | 1.645 [DEFAULT] | `ge=edge_z, le=2.326` | fast-path disable |
| `edge_disable_days` | 14 [DEFAULT] (spec 04) | `ge=1, le=14` | cannot be made slower |
| `shadow_min_days` | 14 [DEFAULT] | `ge=14` | §3 |
| `shadow_min_n` | 100 [DEFAULT] | `ge=50` | independent outcomes in shadow window |
| `shadow_brier_margin` | 0.005 [DEFAULT] | `ge=0.0, le=0.01` | non-inferiority margin |
| `promotion_min_interval_days` | 7 [DEFAULT] (spec 04 §2) | `ge=7` | per artifact kind |

Scaling by cadence (outcome counts are **[UNVERIFIED — depends on live decision rate / R1 switch rate]**):

| Source cadence | Outcome unit | Time to `edge_min_n` | Consequence |
|---|---|---|---|
| 5 m, 1 h horizon, 2 symbols | bracket label | ≤ 48 independent/day max → days–weeks | governor works as designed |
| Daily long/flat | completed episode | a few/year per coin → years | effectively always `UNPROVEN`; LIVE refused under decision 4 unless operator chooses decision 5 |
| Weekly | episode | longer still | same |

### 2.6 Journal and escalation
- New append-only table `edge_state(ts, source, state, n, k, b_hat, line, ucb, below_days, reason)`, written on every
  transition and once per 00:00 UTC evaluation.
- `EscalationEvent.kind` gains: `edge_step_down` (warn), `edge_disabled` (critical → operator), `edge_reenabled`
  (info), `edge_reenable_refused` (warn), `source_killed` (critical), `source_unkilled` (info), `shadow_verdict` (info).
- W5 digest (`specs/09_w5_operator_ops.md`, "Edge monitor: not built (W3)") then shows state, `p̂`, `line`, `n` per source.

## 3. Shadow period for any new artifact

- **Artifact kinds:** `calibration_map` (CalibrationArtifact), `model` (any p_win/decision producer), `threshold` (a
  RiskLimits/StrategyConfig change that alters which decisions trade). A pre-registered R1-type rule has no fitted
  parameters, so changing one means a new pre-registered study, not a shadow swap.
- **Flow (extends, never bypasses, `candidates/`):** nightly writes a candidate (unchanged, create-only) → regression
  suite → operator copies it into `config/shadow/<kind>/<artifact_id>.json` with a manifest (`sha256`, `fit_window_end`,
  `approved_by`, `started_ts`) → trader loads it at start **in shadow** → nightly writes
  `candidates/shadow_verdict_<artifact_id>_<day>.json` (`PASS | FAIL | INSUFFICIENT`) → operator promotes by copying
  into `config/` → regression suite again → restart. Nothing is promoted automatically.
- **Side by side:** for each decision the trader computes the active and the shadow outputs (`p_cal`, gate pass,
  size) and journals them in a new table `shadow_eval(decision_id, artifact_id, kind, p_active, p_shadow,
  pass_active, pass_shadow, risk_active, risk_shadow)`. **Sizing and orders always use the active artifact.** Shadow
  code paths cannot reach `_issue` (import/AST test).
- **Promotion test:** only outcomes with `as_of_ts > max(started_ts, fit_window_end)` count (no in-sample leak).
  Requires `≥ shadow_min_days` **and** `≥ shadow_min_n` independent outcomes. Probabilistic kinds: paired Brier
  difference `d_i = (p_shadow−y)² − (p_active−y)²`. PASS iff `mean(d) ≤ 0` **and** the one-sided 95 % upper bound of
  `mean(d)` ≤ `shadow_brier_margin`. Threshold/decision kinds: non-inferiority on mean net R of the would-trade sets
  (same bound form, margin `[DEFAULT] 0.02 R`). The shadow artifact's own edge monitor must also not be `STEP_DOWN` or worse.
- **Cadence:** at most one promotion per kind per `promotion_min_interval_days`. Activation happens only at trader
  start, and preflight refuses an active-artifact hash change while a position from that source is open
  ("never mid-trade").
- At daily cadence, `shadow_min_n` is the binding constraint (months to years). Spec states this; the floor is not lowered.

## 4. Per-source kill flags and report additions

- **Kill flags (`src/risk/source_flags.py`, `SourceFlags`):** the operator creates `data/edge_flags/<source>.killed`
  (path resolved against the project root, like `KILL_SWITCH_PATH`). The trader heartbeat (1 s, `src/trader/main.py`)
  polls it, so **no restart is needed**. The source is blocked at G2 with `G2_SOURCE_KILLED`, and `source_killed` is
  journaled. Deleting the file un-kills the operator flag only. It never clears a governor `DISABLED`. An unreadable flag directory
  → all sources treated as killed (fail closed). W5's remote channel may create, never delete, these files
  (consistent with W5 I1, open decision 6).
- **Report (`src/review/nightly_postmortem.py`, `src/review/brier.py`):** on independent outcomes, per source, for both
  `p_dir` and the active `p_cal`:
  - `ece(p, y, n_bins=10)`: weighted mean |mean_p − freq| over the existing `reliability_bins`.
  - `calibration_slope_intercept(p, y)`: logistic regression of `y` on `logit(p)` (slope 1, intercept 0 = calibrated),
    numpy only (already a dependency).
  - Rolling hit-rate vs line: per evaluation day, `p̂`, `UCB`, `line`, `breakeven_p(b̂)`, `n`, state, as a table in
    `reports/nightly_<day>.md` and a series on the dashboard (`src/dashboard/reader.py` reads `edge_state`, read-only).
  - Shadow section: Brier active vs shadow, `mean(d)` and its bound, days and n accrued, verdict.

## 5. Acceptance criteria and tests (Phase 4 writes them first)

1. Synthetic stream with hit rate decaying from above to below the line: `STEP_DOWN` fires at the first outcome where
   `UCB < line` with `n ≥ edge_min_n`, `DISABLED` after exactly `edge_disable_days` consecutive below-days. Expected counts are computed by hand in the test.
2. Confidently negative stream → `DISABLED` immediately via `edge_disable_z`.
3. Property (hypothesis): for any outcome sequence, the state rank never decreases without an ack, and the combined
   Kelly/caps are never greater than the L8 ladder alone.
4. Re-enable: no ack → impossible; ack while `p̂ < line` → refused + journaled; ack skips a step → refused.
5. Asymmetric payoff: with `b̂ = 2`, a 40 % hit rate is above a 36.3 % line (`1/3 + 0.03`), so no trip. With `b̂ = 1`, a
   52 % hit rate is below the 53 % line, so it can trip. This shows the line is not 50 %.
6. Model outputs cannot move the governor: mutating `p_dir`/`confidence` on identical labels → identical state.
7. Restart: state recomputed from the journal equals the pre-restart state, and a deleted `edge_state` row changes nothing.
8. Kill flag created mid-run → next decision is `G2_SOURCE_KILLED` without a restart; an unreadable flag dir → all killed.
9. Shadow: the shadow artifact never sizes an order (journal diff); outcomes before `fit_window_end` are excluded; a
   worse-Brier shadow → `FAIL`; too few days or outcomes → `INSUFFICIENT`.
10. Validators: every new field rejects values outside its envelope; `edge_min_n > edge_window_n` is rejected.
11. Lookahead: the monitor at time T uses only outcomes with `resolved_ts ≤ T` (causal test).
12. ECE / slope: a perfectly calibrated synthetic set gives ECE ≈ 0, slope ≈ 1, intercept ≈ 0. A set with known
    over-confidence gives slope < 1.

## 6. Risks

- **Slow-source blindness:** daily/weekly sources rarely reach `edge_min_n`; the governor gives little protection there.
- **b̂ noise:** with few wins, `b̂` (and so the line) is unstable. That is why `edge_min_n` has a floor and the test uses a bound.
- **Selection effects:** the eligible set depends on gate thresholds, so a threshold change shifts the population.
  Threshold changes therefore go through shadow (§3).
- **Regime dependence:** W0d found results split by regime, so a trip may mean "bear regime" rather than "dead
  model". The ratchet accepts that cost on purpose. Re-enable is an operator decision.
- **Overlap with the nightly holdout reuse (W4):** shadow windows are forward-only and never feed a fit.

## 7. Out of scope

Live venue adapter (spec 01 §2.1); choosing which source goes live (W2/R1 decisions); automatic retraining or
promotion; changing L8 values; new sources in the `ReflexDecision.source` Literal; the W4 sealed test window.

## 8. Open decisions for the operator

1. Confirm the [DEFAULT] values in §2.5 (`edge_window_n` 100, `edge_min_n` 50, `edge_z` 1.0, `edge_disable_days` 14).
2. Composition with L8 `STEP_DOWN`: field-wise `min` (proposed) or product (stricter: 0.0625 Kelly when both are active).
3. Lock `edge_buffer` with a floor (e.g. `ge=0.02`)? Today `ge=0.0` lets a config set the line to raw breakeven.
4. LIVE preflight requires every allowed source to be `NORMAL` (proposed), so `UNPROVEN` blocks live.
5. For daily/weekly sources, accept that 4 means "no live for years", **or** add a benchmark-relative monitor
   (rolling ΔSharpe vs hold, R1's metric) as a second governor input. That would be a separate spec.
6. May the W5 phone channel create per-source kill flags (create-only), or only the global kill switch?
7. Should `STEP_DOWN` auto-clear with hysteresis like L8 (`step_down_clear_below`) instead of needing an ack? Proposed: no.
8. Shadow margin for threshold kinds (0.02 R [DEFAULT]) and whether `shadow_min_days` should scale with cadence.
