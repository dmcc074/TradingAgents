\\# Autonomous Crypto Trading System — Project Instructions







\\## Core Architecture: Brain vs. Reflex



Maintain a strict separation between the two execution layers. Never blur their responsibilities:



1\\. \\\*\\\*Brain (Slow / Offline / Deep):\\\*\\\* Runs research, thesis generation, code architecture, and nightly post-mortems. Never sits in the hot execution path.



2\\. \\\*\\\*Reflex (Fast / Online / Typed):\\\*\\\* Evaluates a compact numeric state snapshot (<400 tokens) and returns a strictly typed JSON decision (`regime`, `direction`, `confidence`, `toxic\\\_flow`, `setup\\\_quality`, `risk\\\_state`).



3\\. \\\*\\\*Deterministic Engine (Code):\\\*\\\* Owns all market data ingestion, feature calculation, pre-filtering, position sizing, risk checks, and order execution. The model only judges; code owns every threshold, size, and side effect.







\\## Non-Negotiable Engineering \\\& Safety Invariants



\\- \\\*\\\*Execution Safety Default:\\\*\\\* The system MUST default to `EXECUTION\\\_MODE=paper`. Live order routing must be locked behind an explicit environment flag (`LIVE\\\_TRADING\\\_CONFIRMED=true`) and an armed kill-switch file/flag.



\\- \\\*\\\*No Future Leakage:\\\*\\\* Every state snapshot must enforce strict causal timestamps (`feature\\\_timestamp <= decision\\\_timestamp`). Write unit tests explicitly asserting zero lookahead bias.



\\- \\\*\\\*Hard Deterministic Risk Layer (Model Cannot Override):\\\*\\\*



\&#x20; - Max portfolio drawdown: `15%` (triggers immediate halt + kill switch).



\&#x20; - Max position size \\\& max daily loss enforced in Python before any order payload is constructed.



\&#x20; - Pre-trade gates: Execute only if `setup\\\_quality >= 2`, `confidence > 0.80`, `toxic\\\_flow == False`, and `risk\\\_state == "safe"`.



\&#x20; - Position sizing: Fractional Kelly derived from calibrated probability, hard-capped at `0.25x` (quarter Kelly).



\&#x20; - Escalation trigger: If `confidence < 0.60` or `regime == "crisis"`, block execution and log an escalation event for Brain review.



\\- \\\*\\\*Cost \\\& Rate Discipline:\\\*\\\* Include a deterministic wake-up filter in the state engine so the Reflex API is not polled on stagnant ticks/candles. Model realistic taker/maker fees and slippage in all backtests and paper fills.



\\- \\\*\\\*Safe Self-Improvement:\\\*\\\* The overnight review loop computes Brier calibration scores and proposes schema/threshold updates into a `candidates/` directory or pull request. It must NEVER overwrite live production configs without passing regression tests and operator approval.







\\## Repository Layout



\\- `specs/` — Architecture specs, phase plans, and typed decision schemas (`schemas.py`).



\\- `research/` — Market regime reports, asset theses, bear cases, and invalidation criteria (isolated from runtime code).



\\- `src/state/` — Deterministic order book/candle ingestion, feature math, causal timestamp guards, and <400-token serializer.



\\- `src/reflex/` — Typed Reflex client adapter (Jev / OpenAI-compatible structured output endpoint) with strict timeout and fallback to `hold`.



\\- `src/risk/` — Hard deterministic risk engine, fractional Kelly sizer, kill switch, and circuit breakers.



\\- `src/execution/` — Exchange adapter (paper simulator + target venue) and idempotent order manager.



\\- `src/review/` — Overnight session analyzer, Brier score evaluator, and candidate schema generator.



\\- `tests/` — Unit, property, and replay tests (lookahead checks, risk limit breaches, malformed model JSON, API timeouts).







\\## Workflow \\\& Quality Gates



\\- \\\*\\\*Follow the 6-Phase Build Discipline:\\\*\\\* (1) Spec \\\& Tool Verification -> (2) Architecture -> (3) Implementation Plan -> (4) Test-First Build -> (5) Adversarial Review -> (6) Ship.



\\- \\\*\\\*Stop at Every Gate:\\\*\\\* Present the deliverable for the current phase and wait for explicit operator approval before advancing to the next phase.



\\- \\\*\\\*Verify External Tools First:\\\*\\\* Before writing code against `agenkit` (http://agenkit.xyz) or `Jev` (http://console.typesafe.ai), inspect the local environment and fetch their actual documentation/APIs. Never fabricate SDK imports. If an external package is unavailable, build against a clean Python `Protocol` interface with a working reference implementation.



\\- \\\*\\\*No Unverified Metrics:\\\*\\\* Never invent market data, TVL, unlock dates, or prices. Cite primary sources with timestamps or explicitly mark placeholders as `\\\[UNVERIFIED - REQUIRES LIVE FEED]`.





