# Phase 3 — Test Plan & Phase 4 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `subagent-driven-development` (recommended) or `executing-plans` to implement this plan task-by-task, under `test-driven-development`. Steps use checkbox (`- [ ]`) syntax for tracking. Skill routing is fixed by `specs/02_architecture.md` §1.2 (AgenKit governs; superpowers only for `dispatching-parallel-agents` / `writing-skills`).

**Goal:** Turn every RED test in `tests/` GREEN in a gated order (4a data and edge falsification → 4b risk and execution → 4c review) without ever loosening a test or a locked parameter.

**Architecture:** `specs/02_architecture.md` (exact module signatures §5, data model §6, failure strategy §7, state machine §8). Contracts are in `specs/schemas.py`. **The tests are the executable spec.**

**Tech Stack:** Python ≥ 3.12, pydantic 2.12, `typesafe-sdk==0.7.6`, websockets, httpx, numpy (trader only), truststore; pytest 9, pytest-asyncio (auto mode), hypothesis. Dependencies are managed with `uv`; `[tool.uv] package = false`; pytest `pythonpath = ["."]`.

Revision 1 · 2026-12-05 · Gate 3 deliverable · status: **awaiting operator approval**

## Global Constraints

Every task implicitly includes all of these. Values are copied verbatim from the locked parameters (02 §0) and CLAUDE.md.

- `EXECUTION_MODE` missing or unknown → `paper`. Live requires `EXECUTION_MODE=live`, `LIVE_TRADING_CONFIRMED=true` (exact lowercase), an armed kill switch, **and** a live adapter. No live adapter may be written until the operator selects a venue.
- `KILL_SWITCH_PATH` is resolved against the project root, never the CWD.
- **L1** UK spot, long/flat only. `short` → `G4_SHORT_NOT_ALLOWED` (hold) unless `ALLOW_SHORT_PERPS=true` **and** `cost_profile == "perps"`. Setting the flag with a spot profile → `ConfigError`.
- **L2** Cost profiles: `uk_spot_limit`, `uk_spot_market`, `perps`. Every backtest and paper fill charges fees and slippage.
- **L3** Decisions happen only at 5 m closes (`decision_interval_s == 300`), and only when the wake-up filter fires.
- **L4** K = 5 concurrent Jev calls. Disagreement and consensus are logged on every decision. Abstain to FLAT when consensus < 0.8 or `pmax_std` > 0.08. Fewer than 3 OK samples → fallback HOLD.
- **L5** Jev has no `temperature`/`seed`. Never send them. Pin `jev-1.14.0`. No SDK retries (`max_retries=0`), 1.2 s per call, 1.5 s total.
- **L6** Serialized state ≤ 504 chars, i.e. `estimate_state_tokens` ≤ 360. Measured state tokens > 360 → HOLD.
- **L7** Python computes stop and TP (`risk.brackets`). An entry never exists without a stop; if the stop is missing at the 2 s deadline → flatten.
- **L8** Ladder (inclusive boundaries):
  - 3 % daily loss → flatten and `PAUSED_DAILY` until 00:00 UTC.
  - 5 % DD → caps × 0.5 and Kelly 0.125.
  - 10 % DD → `REDUCE_ONLY` and Brain escalation.
  - 15 % DD → flatten, trip the kill switch, `HALTED`.
- **L9** `src/recorder` and `src/marketdata` never import `src.trader/reflex/risk/execution/state/backtest/review`, `typesafe_sdk` or `numpy`.
- No lookahead: `feature event_ts ≤ as_of_ts`, `recv_ts ≤ built_ts`, closed bars are immutable.
- Fees cited from primary sources with retrieval dates. Never invent market data; mark unknowns `[UNVERIFIED - REQUIRES LIVE FEED]`.
- TLS: `uv --system-certs` and `truststore`. Never disable verification. Never print or log secrets.
- Never read, write or stage `research/`. The review loop writes only `candidates/` and `reports/`.
- **A test may only be changed** if it contradicts 02/schemas. Any such change is listed in the task's commit message and raised at the next gate.

---

## 1. Status at Gate 3 (actual run)

Command: `uv run --system-certs pytest tests -q -p no:cacheprovider`

```
211 failed, 62 passed, 4 skipped
```

The figures were re-run after adding the recorder tests; see §8. They were classified from JUnit XML:

| Outcome | Count | Meaning |
|---|---|---|
| **GREEN** | 60 contract + 2 | `specs/schemas.py` contracts (snapshot, decision, config, JSON-Schema freshness). One fixture-integrity check. `specs/schemas.py` dependency boundary. |
| **RED** | 211 | Every failure is `RED — not implemented yet: <src module>` raised by `tests/conftest.py::impl()`. **0 failures for any other reason** (no collection errors, no broken fixtures). |
| **SKIPPED** | 4 | `tests/live/` — opt-in real Jev calls (`TA_RUN_LIVE=1`). |

### How RED works

- Tests import Phase-4 modules only through `impl("src.x.y")`.
- A missing module fails the test with a one-line RED message. It is never a skip and never a collection error.
- An `ImportError` *inside* an existing module still raises normally, so real bugs are not masked.

---

## 2. Test Conventions

| Topic | Rule |
|---|---|
| Layout | `tests/contracts/` (schemas, GREEN now) · `tests/unit/<package>/` mirrors `src/<package>/` · `tests/property/` (hypothesis) · `tests/replay/` (end to end) · `tests/live/` (opt-in network) |
| Markers | `contract`, `live` (`--strict-markers`). Unit tests have no marker. |
| Async | `asyncio_mode = "auto"`, `asyncio_default_fixture_loop_scope = "function"` |
| Network | **None** outside `tests/live/`. Jev is faked by `tests/unit/reflex/fakes.py::FakeTypeSafe`, which returns **real** `typesafe_sdk.SystemOneResponse` objects. Score `probabilities`/`legend` use **int keys** (SDK requirement, verified). |
| Time | `ReplayClock(T0)` with `T0 = 2026-12-01T12:00Z` (a 5 m boundary). Tests never call `datetime.now()`. |
| Fixtures | `tests/conftest.py`: `TYPICAL_SNAPSHOT` (467 chars, measured 320 tokens), `MAX_WIDTH_SNAPSHOT` (521 chars, measured 371 tokens → must be rejected), `make_envelope`, `make_raw`, `make_decision`, `make_fallback`. |
| Floats | Hand-computed expectations use `pytest.approx`. Mapper thresholds are inclusive with a 1e-9 tolerance (02 §5.5). Ladder tiers use relative ε 1e-9 (02 §5.6). |
| Commands | Contracts: `uv run --system-certs pytest -m contract` · one file: `uv run --system-certs pytest tests/unit/risk/test_risk_ladder.py -v` · all: `uv run --system-certs pytest tests` · live: `TA_RUN_LIVE=1 uv run --system-certs pytest -m live tests/live` |

---

## 3. Traceability — requirement → tests

| Req | Requirement | Tests (file :: test) | At Gate 3 |
|---|---|---|---|
| **Causal** | `feature_ts ≤ decision_ts`; zero lookahead | `contracts/test_snapshot_contract` :: `test_feature_event_after_as_of_is_rejected` (1 µs), `…exactly_at_as_of_is_allowed`, `…received_after_built…`, `…built_before_as_of…`, `test_as_of_must_be_a_5m_boundary`, `…key_sets_must_match`, `…sha256…` · `unit/state/test_causal_guard` (future feature per group, recv after build, staleness 5 s / 120 s) · `property/test_no_lookahead` (bars contain only `[open, close)` trades; **mutation test**: arbitrary future trades never change bars closed at T) · `unit/state/test_bars` (trade at `close_ts` → next bar; late trade counted, never applied) · `contracts/test_decision_contract::test_decision_before_as_of_is_rejected` · `replay/test_end_to_end_paper::…no_lookahead` | contracts GREEN + behaviour RED |
| **L6** | ≤ 360-token state | `contracts/test_snapshot_contract` :: `test_budget_constants_are_consistent` (504 → 360; 505 → 361), `test_typical_snapshot_fits_budget…` (467), `test_max_width_snapshot_is_valid_but_over_budget`, `test_envelope_rejects_serialized_over_504_chars` · `unit/state/test_serializer_budget` (canonical bytes, sha256, estimator parity, `TokenBudgetExceeded ⊂ SnapshotInvalid`, **hypothesis over the full legal field space**: output ≤ 504 chars or raise) · `unit/reflex/test_jev_client` :: `…over_360_fail_closed` (361 → `TOKEN_BUDGET`), `…at_360_are_accepted` · `live/test_jev_live` (typical ≤ 360 measured; max-width > 360 measured) | contracts GREEN + behaviour RED + live opt-in |
| **L4** | 5-call consensus abstention + disagreement metric | `unit/reflex/test_ensemble_consensus` :: pairwise disagreement (0, 0.4, 0.7, 0.8), modal consensus (1, 0.8, 0.6, ⅔, 0.4), `test_four_of_five_consensus_is_enough`, `test_three_of_five_consensus_abstains_to_hold` (`LOW_CONSENSUS`), `test_unstable_probabilities_abstain…` (`UNSTABLE`, std 0.16), `…needs_at_least_three_samples`, `test_means_are_element_wise…` · `unit/reflex/test_jev_client` :: 5 concurrent pinned calls, `max_retries=0`, exact state sent, `test_low_consensus_ensemble_holds` (end to end through the SDK fake), < 3 in budget → `INSUFFICIENT_SAMPLES` within 2 s, 3 in budget → decision, SDK errors never propagate, every sample cached · `contracts/test_decision_contract` :: abstained ⇒ FLAT, else argmax, `samples_requested == 5`, `samples_ok ≥ 3`, tie → FLAT · `contracts/test_config_contract::test_consensus_threshold_cannot_drop_below_four_of_five` · `unit/risk/test_gates::test_abstained_hold_is_flat` | contracts GREEN + behaviour RED |
| **L5** | No temperature/seed; pinned model | `contracts/test_decision_contract::test_jev_decision_requires_pinned_model` (latest, preview, None) · `contracts/test_config_contract::test_reflex_ensemble_and_budget_are_locked` · `live/test_jev_live::test_sampling_controls_are_still_rejected`, `test_pinned_model_is_served` | contracts GREEN + live opt-in |
| **L7** | Mandatory code-owned SL/TP | `unit/risk/test_sl_tp_mandatory` :: long ATR 28 → stop 99.58 / TP 100.84, short mirrored, clip 25/250 bp, FLAT → `ValueError`, `Authorization` not constructible (`TypeError`), stop/TP on the wrong side or missing → rejected, `_issue` imported **only** by `src/risk/engine.py` (AST scan), `OrderPayload` not constructible, **OrderManager places entry → stop → TP**, **stop rejected twice → flatten (reduce-only exit)**, deterministic `client_order_id` · `contracts/test_decision_contract` :: no price/size fields; `stop_px` smuggling → `extra_forbidden` · `replay/test_end_to_end_paper::test_every_entry_has_stop_and_tp…` | contracts GREEN + behaviour RED |
| **L8** 3 % daily | Flatten + halt to next 00:00 UTC | `unit/risk/test_risk_ladder` :: `…inclusive_at_3_percent` (2.99 % no, 3.00 % yes, `halted_until` = next midnight), `…releases_at_next_utc_midnight_with_new_day_start`, `test_daily_breach_actions_flatten_and_pause` · `unit/risk/test_gates` (`G10_DAILY_LOSS`) · `unit/execution/test_mode_machine` (`PAUSED_DAILY` blocks entries) · `contracts/test_config_contract` (0.03 locked both ways) | contracts GREEN + behaviour RED |
| **L8** 5 % | Caps × 0.5, Kelly 0.25 → 0.125 | `unit/risk/test_risk_ladder` :: boundary 9 501 vs 9 500, HWM-relative, hysteresis (3.1 % stays, 2.8 % clears), `test_step_down_tier_halves_caps_and_uses_eighth_kelly` (0.125 / 0.25 % / 0.5× / 0.75×), `test_step_down_action_is_a_warning_escalation_only` · `unit/risk/test_kelly_sizing::test_step_down_halves_risk_cap` · `unit/risk/test_gates::test_step_down_tier_still_allows_entries` · `contracts/test_config_contract` (Kelly ≤ 0.125, cap factor 0.5) | contracts GREEN + behaviour RED |
| **L8** 10 % | Reduce-only + Brain escalation | `unit/risk/test_risk_ladder` :: boundary 9 001 vs 9 000, `test_reduce_only_needs_operator_ack_and_recovery`, `…enters_mode_and_escalates_to_brain` (`brain_review_drawdown`, CRITICAL; no flatten / no kill), no entries · `unit/risk/test_gates` (`G0_REDUCE_ONLY`, `G10_DRAWDOWN`) · `unit/execution/test_mode_machine` (REDUCE_ONLY → running or HALTED) | contracts GREEN + behaviour RED |
| **L8** 15 % | Hard halt + armed kill switch | `unit/risk/test_risk_ladder` :: boundary 8 501 vs 8 500, `test_halt_never_clears`, `…flattens_trips_kill_switch_and_halts_in_that_order`, `test_jumping_straight_to_halt…`, kill switch atomic + idempotent, absolute path only, unarmed parent → `KillSwitchError` · `unit/execution/test_mode_machine` (HALTED absorbing) · `unit/risk/test_gates` (`G0_KILL_SWITCH` wins first) | contracts GREEN + behaviour RED |
| **L1** | UK spot long/flat; shorts gated | `unit/risk/test_gates` :: `test_short_is_blocked_on_uk_spot_by_default`, `test_short_allowed_only_with_flag_and_perps_profile` · `unit/execution/test_mode_machine::test_allow_short_perps_with_spot_profile_refuses_to_start` · `contracts/test_config_contract` (default `uk_spot_market`, `shorts_allowed` False, flag+spot → error) | contracts GREEN + behaviour RED |
| **L2** | Cost profiles | `contracts/test_config_contract::test_cost_profiles_kind_consistency` · `replay/test_end_to_end_paper::test_costs_are_charged_on_every_fill` · Phase 4a edge report (§4 Task 4a-6) | contracts GREEN + behaviour RED |
| **L3** | 5 m cadence + wake-up filter | `contracts/test_config_contract::test_cadence_is_locked_to_five_minutes` · `unit/state/test_wakeup` (stagnant → no call; return / volume / vol-regime / book shocks; in-position; heartbeat 60 min or first call; suppressed in HALTED / PAUSED / REFUSED and in flat cooldown) | contracts GREEN + behaviour RED |
| **L9** | Decoupled recorder | `unit/test_import_boundaries` (static AST + **runtime `sys.modules` closure in a subprocess**; no AgenKit / research imports) · `unit/recorder/test_recorder_service` (reconnect + gap + status) · `unit/marketdata/test_event_store` (round trip, hourly rotation + sha256, corruption detected, gap events, replay order) | contracts GREEN + behaviour RED |
| **Gates** | G0–G13, first failure wins | `unit/risk/test_gates` (32 parametrised cases incl. every ReasonCode, confidence exactly 0.80 → G5, low confidence & crisis escalate) · `unit/risk/test_kelly_sizing` (b = 73/53, risk-cap binds, `G11_NO_EDGE`, cold start, gross cap) | behaviour RED |
| **Safety** | Paper default, flag parsing, live refused, secrets | `unit/execution/test_mode_machine` (6 env cases, 6 flag cases, root-anchored kill switch, `live_guard` refuses in this build, API key not in `repr(Settings)`) | behaviour RED |
| **Review** | Brier, candidates-only writes | `unit/review/test_brier_and_candidates` (Brier 0.115, by group, input validation, isotonic monotone, 5 traversal attempts refused, no overwrite) | behaviour RED |

---

## 4. Phase 4 Implementation Order

Each task follows TDD: **(1)** run its RED tests and confirm they fail with `RED — not implemented yet: <module>`, **(2)** implement the 02 §5 signatures, **(3)** run until GREEN, **(4)** run the full suite (no regressions; contracts stay GREEN), **(5)** commit only `src/<pkg>`, its tests and its config (never `research/`).

### 4a — Data & edge falsification (stop at Gate 4a if there is no edge)

#### Task 4a-1: common core

- **Files:**
  - `src/__init__.py`
  - `src/common/{__init__,clock,ids,errors,config,journal,metrics,tls}.py`
  - `.env.example` (flag names only)
- **Interfaces:** produces `Clock`, `LiveClock`, `ReplayClock(start)`, the error hierarchy (`TAError` …), `resolve_execution_mode`, `parse_bool_flag`, `load_settings`, `Settings`, `Journal(path).start()`, `Metrics`, `decision_id_for`, `client_order_id`.
- **Turns GREEN:** `test_mode_machine.py` config cases (12 + 3).
- [ ] Run: `uv run --system-certs pytest tests/unit/execution/test_mode_machine.py -k "execution_mode or bool_flags or kill_switch_path or allow_short or api_key" -v`. Expected now: 15 RED. Expected after: 15 PASS.

#### Task 4a-2: marketdata + recorder + Ubuntu unit (deploy immediately)

- **Files:**
  - `src/marketdata/{__init__,feed,hyperliquid_public,event_store,replay_feed,binance_history}.py`
  - `src/recorder/{__init__,__main__,service,status}.py`
  - `config/recorder.toml`
  - `deploy/ubuntu/{ta-recorder.service,README.md}`
- **Interfaces:** see 02 §5.2 and §5.3. `RecorderService(..., backoff_s=...)`.
- **Turns GREEN:**
  - `tests/unit/marketdata/test_event_store.py` (5)
  - `tests/unit/recorder/test_recorder_service.py` (2)
  - `tests/unit/test_import_boundaries.py` (2 recorder tests)
- [ ] Run: `uv run --system-certs pytest tests/unit/marketdata tests/unit/recorder tests/unit/test_import_boundaries.py -v`
- [ ] Manual on Ubuntu:
  - `systemctl enable --now ta-recorder` with `Restart=always`.
  - After 10 min, check `status.json` is `healthy`, `events_total` is rising, and hourly files are present.
- **Do not wait for the rest of 4a** before deploying. Flow data cannot be backfilled (spec 01 assumption 17).

#### Task 4a-3: state

- **Files:** `src/state/{__init__,types,bars,features,causal,snapshot,serializer,wakeup}.py`
- **Turns GREEN:**
  - `tests/unit/state/*` (37)
  - `tests/property/test_no_lookahead.py` (3)
- [ ] Run: `uv run --system-certs pytest tests/unit/state tests/property -v`

#### Task 4a-4: reflex

- **Files:**
  - `src/reflex/{__init__,protocol,questions,ensemble,mapper,fallback,cache,jev_client,rule_baseline}.py`
  - `config/reflex.toml`
- **Note:** `superpowers:dispatching-parallel-agents` is allowed for running 4a-3 ∥ 4a-4. They share only `specs/schemas.py`.
- **Turns GREEN:** `tests/unit/reflex/*` (37)
- [ ] Run: `uv run --system-certs pytest tests/unit/reflex -v`
- [ ] Then the live check: `TA_RUN_LIVE=1 uv run --system-certs pytest -m live tests/live -v` (4 tests, ~12 calls).

#### Task 4a-5: offline replay + labeler + controls

- **Files:**
  - `src/backtest/{__init__,__main__,replay,bracket_labeler,controls}.py`
  - `src/execution/costs.py`
  - `config/cost_scenarios.toml` (fees from 02 ADR-0007 with `source_url` and `retrieved`)
- **Turns GREEN:** none yet. Replay e2e needs 4b.
- **New tests (written first):**
  - `tests/unit/backtest/test_bracket_labeler.py`: same-bar stop & TP → LOSS; time stop; costs subtracted.
  - `tests/unit/execution/test_costs.py`: 120 / 160 / 10 bp round trips plus funding.

#### Task 4a-6: edge evaluation → **Gate 4a**

- **Files:** `src/review/{brier,calibrate_fit,edge_eval}.py`, `reports/04a_edge_eval.md`
- **Turns GREEN:** Brier + isotonic tests (4).
- **Deliverable:** Jev vs `rule_baseline` vs `RandomReflex`, × 3 cost profiles. Include gate pass rate, ensemble disagreement/abstention rates, and bootstrap CIs.
- **Stop for operator go/no-go.**

### 4b — Risk & execution (only after a GO at Gate 4a)

#### Task 4b-1: risk pure core

- **Files:** `src/risk/{__init__,limits,brackets,kelly,calibration,gates,circuit_breakers,kill_switch}.py`
- **Turns GREEN:**
  - `test_risk_ladder.py` (27)
  - `test_kelly_sizing.py` (6)
  - `test_gates.py` (32)
  - bracket tests in `test_sl_tp_mandatory.py` (6)
- [ ] Run: `uv run --system-certs pytest tests/unit/risk -k "not test_sl_tp_mandatory or bracket or clipped" -v`

#### Task 4b-2: authorization + engine + payload + order manager + paper adapter

- **Files:**
  - `src/risk/{authorization,engine}.py`
  - `src/execution/{__init__,protocol,payload,paper,order_manager,portfolio,reconcile,mode}.py`
- **Turns GREEN:**
  - the rest of `test_sl_tp_mandatory.py` (12)
  - the `ModeController` / `live_guard` cases in `test_mode_machine.py` (11)
- [ ] Run: `uv run --system-certs pytest tests/unit/risk tests/unit/execution -v`

#### Task 4b-3: trader composition + replay e2e

- **Files:**
  - `src/trader/{__init__,__main__,main,preflight,loop}.py`
  - `tests/replay/fixtures/btc_2h_synthetic/` (generated by a committed script `tests/replay/make_fixture.py`, seeded; **synthetic, labelled `source="synthetic"`**)
- **Turns GREEN:**
  - `tests/replay/test_end_to_end_paper.py` (3)
  - `test_import_boundaries.py` (all)
- [ ] Run: `uv run --system-certs pytest tests -v`. Expected: everything except 4c GREEN.
- [ ] Then 72 h paper soak on the PC.

### 4c — Review loop

#### Task 4c-1: analyzer + candidates + nightly entry point

- **Files:** `src/review/{__main__,analyzer,candidates}.py`
- **Turns GREEN:** candidates tests (7).
- **Rules:** writes only `candidates/` and `reports/`. Never overwrites. Never touches `config/` or `research/`.
- [ ] Run: `uv run --system-certs pytest tests -v`. Expected: **all GREEN** (live skipped unless opted in).

Phase 5 (adversarial review, `quant-risk-audit`) and Phase 6 (ship: `ta-trader.service`, `ta-review.service/.timer`) follow and are out of scope here.

---

## 5. Deviations from the `writing-plans` template (deliberate)

1. **Location:** `specs/03_test_plan.md`, per the operator's instruction and the CLAUDE.md layout. The skill's default is `docs/plans/`.
2. **No inlined implementation code.** Exact signatures live in 02 §5 and contracts in `specs/schemas.py`. The failing tests *are* the step-1 code for every task. Repeating ~3 000 lines here would create a second, drifting source of truth. Each task's "write the failing test" step is therefore already done.
3. **Task granularity** is per package rather than per 2–5-minute step. Sub-steps are the per-file test commands above. `subagent-driven-development` splits further at dispatch.

## 6. Test-side risks to watch in Phase 4

- **Float boundaries** (`setup_quality` 0.60 tail, risk 0.50 / 0.25, crisis 0.25, toxic 0.30, confidence exactly 0.80) are exact in IEEE for the fixtures used (verified). Implementations must still apply the 1e-9 tolerance from 02, or numpy reductions may flip them.
- **`test_fewer_than_three_answers_within_budget_falls_back`** uses wall-clock (< 2 s). If CI is slow, move it behind a `ReplayClock`-driven timeout. Do not loosen the 1.5 s budget.
- **Recorder Windows/Linux portability:** `test_import_boundaries` launches a subprocess with `sys.executable -I`. It must pass on the Ubuntu target as well as the PC.
- **Live tests cost money and depend on the vendor.** They are opt-in and must never run in CI by default.
- `make_decision(regime=Regime.CRISIS)` with crisis probability 0 is accepted by the contract: the contract checks consistency only for confidence/direction. Regime mapping is the mapper's job, tested in `test_mapper_rules`.

## 7. Self-review

- **Coverage.** Every operator-requested area has GREEN contract tests now plus RED behavioural tests: causal timestamps, the 360-token cap, 5-call consensus abstention, mandatory SL/TP, and all 4 ladder tiers (3 % / 5 % / 10 % / 15 %). L1–L10 each map to tests (§3); L10 is a document, verified at the gate.
- **Placeholders.** None. Fixture paths and the generator script are named; RED messages name the exact module.
- **Consistency.** Test calls were checked against 02 §5 signatures:
  - `WakeContext`, `JevSample`, `GateContext`, `SizingResult`, `EffectiveLimits`, `Escalate(kind, severity)`, `EnterMode(mode)`, `RecorderService(backoff_s)`, `Settings` fields.
  - Three contract additions were made to 02 during this phase: the `Settings` dataclass, the `direction_pmax_std` definition (population std of P(argmax of mean)), and recorder reconnect semantics.
  - `estimate_state_tokens` was added to `specs/schemas.py` as exact integer math (`ceil(5n/7)`), fixing a float edge where `floor(360 × 1.4)` = 503.

---

## 8. W0 structure grid tests (added 2026-12-07; plan: `specs/06_w0_implementation_plan.md`)

| File | Covers |
|---|---|
| `tests/unit/marketdata/test_binance_klines.py` | monthly URL; ms (≤2024) and µs (2025+) timestamps; bad-row rejection; gaps; checksum-verified cache |
| `tests/unit/backtest/test_kline_bars.py` | Kline → Bar mapping |
| `tests/unit/backtest/test_structure_costs.py` | cost cases derived only from `config/cost_profiles.toml` |
| `tests/unit/backtest/test_structure_passage.py` | numpy first passage == `label_bracket` on every entry; entry at T+1 open; gap windows dropped |
| `tests/unit/backtest/test_structure_metrics.py` | net R per path, hand-worked cell, independence, CIs, verdicts, drift flag, deterministic report |
| `tests/unit/backtest/test_structure_cli.py` | offline run, create-only re-run, missing/corrupt months, data dir outside the repo, `config/` untouched |
| `tests/unit/test_import_boundaries.py` | runtime packages never import the W0 offline modules |
