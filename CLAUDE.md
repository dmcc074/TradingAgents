# Autonomous Crypto Trading System — Project Instructions

Authoritative Phase 1 spec: `specs/01_system_spec.md` (typed contracts, causal rules, risk limits, state machine, roadmap).

## Core Architecture: Brain vs. Reflex

Maintain a strict separation between the two execution layers. Never blur their responsibilities:

1. **Brain (Slow / Offline / Deep):** Runs research, thesis generation, code architecture, and nightly post-mortems. Never sits in the hot execution path.
2. **Reflex (Fast / Online / Typed):** Evaluates a compact numeric state snapshot (<400 tokens) and returns a strictly typed decision (`regime`, `direction`, `confidence`, `toxic_flow`, `setup_quality`, `risk_state`). The Reflex model is **Jev** (TypeSafe "System One" model), which answers typed questions (Choice / Score / Noul) with probability distributions. It does **not** emit JSON itself, and it is **not** an OpenAI-compatible chat endpoint. Code assembles the `ReflexDecision` from Jev's answers deterministically (spec §3).
3. **Deterministic Engine (Code):** Owns all market data ingestion, feature calculation, pre-filtering, position sizing, risk checks, and order execution. The model only judges; code owns every threshold, size, and side effect.

## Non-Negotiable Engineering & Safety Invariants

- **Execution Safety Default:** The system MUST default to `EXECUTION_MODE=paper`. Live order routing must be locked behind an explicit environment flag (`LIVE_TRADING_CONFIRMED=true`) and an armed kill-switch file/flag. `KILL_SWITCH_PATH` MUST be resolved against the project root, never the current working directory.
- **Venue status:** Paper-only and venue-agnostic until the operator selects a live venue (operator is in the UK; FCA retail crypto-derivatives ban applies — spec §2.1). Do not write a live exchange adapter before that decision.
- **No Future Leakage:** Every state snapshot must enforce strict causal timestamps (`feature_timestamp <= decision_timestamp`). Write unit tests explicitly asserting zero lookahead bias.
- **Hard Deterministic Risk Layer (Model Cannot Override):**
  - Max portfolio drawdown: `15%` (triggers immediate halt + kill switch).
  - Max position size & max daily loss enforced in Python before any order payload is constructed.
  - Pre-trade gates: Execute only if `setup_quality >= 2`, `confidence > 0.80`, `toxic_flow == False`, and `risk_state == "safe"`.
  - Position sizing: Fractional Kelly derived from calibrated probability, hard-capped at `0.25x` (quarter Kelly). Jev's `confidence` is a dispersion measure, not a win probability — Kelly uses the separately fitted `p_cal` (spec §2.4).
  - Escalation trigger: If `confidence < 0.60` or `regime == "crisis"`, block execution and log an escalation event for Brain review.
- **Reflex Robustness:** Jev is non-deterministic. Use the K-sample ensemble with an instability veto, a pinned model id (never `jev-latest`), no SDK retries in the hot path, a hard timeout, and fallback to `hold` (spec §3). Cache every response for reproducible replay.
- **Cost & Rate Discipline:** Include a deterministic wake-up filter in the state engine so the Reflex API is not polled on stagnant ticks/candles. Model realistic taker/maker fees and slippage in all backtests and paper fills.
- **Safe Self-Improvement:** The overnight review loop computes Brier calibration scores and proposes schema/threshold updates into a `candidates/` directory or pull request. It must NEVER overwrite live production configs without passing regression tests and operator approval.

## Repository Layout

- `specs/` — Architecture specs, phase plans, and typed decision schemas (`schemas.py`).
- `research/` — Market regime reports, asset theses, bear cases, and invalidation criteria (isolated from runtime code).
- `src/state/` — Deterministic order book/candle ingestion, feature math, causal timestamp guards, and <400-token serializer.
- `src/reflex/` — Typed Reflex client adapter (Jev via `typesafe-sdk`, ensemble-sampled) with strict timeout and fallback to `hold`.
- `src/risk/` — Hard deterministic risk engine, fractional Kelly sizer, kill switch, and circuit breakers.
- `src/execution/` — Exchange adapter (paper simulator + target venue) and idempotent order manager.
- `src/review/` — Overnight session analyzer, Brier score evaluator, and candidate schema generator.
- `tests/` — Unit, property, and replay tests (lookahead checks, risk limit breaches, malformed model JSON, API timeouts).

## Workflow & Quality Gates

- **Follow the 6-Phase Build Discipline:** (1) Spec & Tool Verification -> (2) Architecture -> (3) Implementation Plan -> (4) Test-First Build -> (5) Adversarial Review -> (6) Ship.
- **Stop at Every Gate:** Present the deliverable for the current phase and wait for explicit operator approval before advancing to the next phase.
- **Verify External Tools First:** Before writing code against an external SDK, inspect the local environment and fetch its actual documentation/APIs. Never fabricate SDK imports. If an external package is unavailable, build against a clean Python `Protocol` interface with a working reference implementation.
  - `Jev` (http://console.typesafe.ai, docs: https://docs.typesafe.ai): runtime dependency, `typesafe-sdk` (pinned; signatures verified in spec §1.2).
  - `AgenKit` (http://agenkit.xyz): a dev-workflow kit installed into `.claude/` (agents, skills, `/agenkit`) — **not** a runtime dependency. Never import it from `src/`.
- **No Unverified Metrics:** Never invent market data, TVL, unlock dates, or prices. Cite primary sources with timestamps or explicitly mark placeholders as `[UNVERIFIED - REQUIRES LIVE FEED]`.
- **Environment note (dev PC):** TLS is intercepted on the Windows dev machine; use system CA stores (`uv --system-certs`, `NODE_OPTIONS=--use-system-ca`, `truststore` in Python). Never disable certificate verification. 24/7 target is an Ubuntu server — keep code OS-portable.
