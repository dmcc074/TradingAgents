# 01 — System Specification (Phase 1)

| | |
|---|---|
| Status | **rev 2 — all Gate 1 items resolved (§8); awaiting go-ahead for Phase 2** |
| Date | 2026-12-05 (rev 1), 2026-12-05 (rev 2: live Jev measurements, UK jurisdiction, AgenKit installed, deployment host) |
| Scope | Environment verification, operational targets, typed contracts, risk invariants, execution state machine, build roadmap |
| Out of scope | Architecture (Phase 2), market research, any `src/` code |

Conventions: **MUST / MUST NOT** = invariant (changeable only via `candidates/` + regression tests + operator approval). **[DEFAULT]** = proposed value, operator may change at Gate 1. **[UNVERIFIED]** = not confirmed from a primary source in this session; must be verified before it is used in code.

---

## 1. Environment & Tool Verification (findings)

### 1.1 Local environment (inspected 2026-12-05)

| Item | Found |
|---|---|
| OS / shell | Windows 11 Home, Git Bash + PowerShell 5.1 |
| Python | 3.12.10 (`python`), 3.13 (`py`); **uv 0.11.15** available |
| Node | v26.12.1, npm 11.6.2 |
| Docker | not installed |
| Relevant Python pkgs (user site) | pydantic 2.12.5, httpx 0.28.0, websockets 16.0, numpy 2.2.6, pandas 2.3.3, pytest 9.0.3, pytest-asyncio 1.4.0, python-binance 1.0.34 |
| Not installed | `typesafe-sdk`, `agenkit`, `hyperliquid-python-sdk`, `ccxt`, `hypothesis` |
| Registry versions (verified) | `typesafe-sdk` 0.7.6 (PyPI) · `@typesafe-ai/sdk` 0.7.0 (npm) · `agenkit` CLI 1.4.0, MIT (npm) · `hyperliquid-python-sdk` 0.24.1 · `ccxt` 4.5.96 |
| Repo | git `master`, 1 commit (`CLAUDE.md`, 3 skills). `.gitignore` **untracked**. `.env` never committed ✅ |
| `.env` | `EXECUTION_MODE=paper` ✅, `LIVE_TRADING_CONFIRMED=false` ✅, `KILL_SWITCH_PATH=./KILL_SWITCH` (relative ⚠), `TYPESAFE_API_KEY` = rev 1: placeholder (401); **rev 2: real key, verified working** ✅ (key was pasted in chat → rotate after setup) |

**⚠ TLS interception on this machine.** `uv` (`invalid peer certificate: UnknownIssuer`) and `npm` (`UNABLE_TO_VERIFY_LEAF_SIGNATURE`) both fail against public registries with default trust stores; they work with `uv --system-certs` and `NODE_OPTIONS=--use-system-ca`. Something (antivirus HTTPS scanning or a proxy) is re-signing TLS. Consequence: exchange websockets and the Jev SDK (`httpx2`) may fail the same way at runtime. Phase 2 will specify `truststore` injection (system CA store) and a startup TLS self-test. Do not "fix" this by disabling verification.

### 1.2 Jev (TypeSafe AI) — the Reflex model

Sources: docs.typesafe.ai (`introduction`, `quickstart`, `confidence`, `primitives/{choice,score,noul}`, `models`, `api/system-one`, `api/errors`, `sdk/python/usage/basic`, `sdk/python/api/constants`), typesafe.ai blog (2026-09-15), and **direct introspection of `typesafe-sdk==0.7.6`**. `console.typesafe.ai` returns HTTP 403 to unauthenticated fetches (rate-limit values not readable).

**Jev is NOT an OpenAI-compatible chat/structured-output endpoint.** CLAUDE.md's description ("Jev / OpenAI-compatible structured output endpoint") is wrong and must be corrected. Jev is a "System One" classifier: you send a `state` plus named typed **questions**, and it returns typed answers with probability distributions. It does not generate text.

| Fact | Value (source) |
|---|---|
| Endpoint | `POST https://api.typesafe.ai/v1/systemone`; `GET /v1/models` |
| Auth | `Authorization: Bearer $TYPESAFE_API_KEY` |
| Env vars | `TYPESAFE_API_KEY` (required), `TYPESAFE_BASE_URL`, `TYPESAFE_DEFAULT_MODEL` (default `jev-latest`), `TYPESAFE_LOG_LEVEL` |
| Models | `jev-1.14.0` (Choice/Score/Noul/Box), `jev-1.13.0`; aliases `jev-latest`, `jev-preview` → `jev-1.14.0` |
| Price | $0.042 / M input tokens; output free. ~700 tok/call → ≈ $0.00003/call |
| Limits | 64k tokens/request, 32k/question; `state` accepts string / object / array; finite numbers only (NaN/Inf rejected); 64 nesting levels |
| Latency (vendor claim) | "70ms–500ms end-to-end", measured from US West Coast; no p50/p99 published |
| Determinism / seed / temperature | **Not documented**; no such request fields |
| Rate limits | Per-org, tokens/s + requests/s, console-only; `429` with `retry-after` |
| Errors | 400, 401, 413, 415, 422, 429, 529 (overloaded, retryable) |

**Question primitives (exact semantics):**

- **Choice**: `criteria: Mapping[str, description]` (≤255 options). Returns `choice` (argmax), `probabilities` (sum to 1), and `confidence = (p_max − 1/n) / (1 − 1/n)`. This is a **dispersion measure normalised by option count, not a win probability.**
- **Score**: `criteria: Sequence[str]` (ordered levels, 1–10). Returns `score` = **probability-weighted mean level index, 0-based** (float), `probabilities` per level, `legend`, and `confidence = max(0, 1 − Σ p_i·|i − m| / MAD_unif)`.
- **Noul**: returns `noul` ∈ [0,1] = P(yes). No `confidence` field. Docs suggest starting thresholds of 0.7 for yes and 0.3 for no.
- Calibration: docs state no calibration metrics. "Calibrated" appears only as a marketing claim. Threshold guidance: "depend on your domain… test with your own data."

**SDK signatures (introspected, `typesafe-sdk` 0.7.6):**

```python
from typesafe_sdk import (AsyncTypeSafeClient, TypeSafeClient, Choice, Score, Noul, RetryPolicy,
    SystemOneResponse, TypeSafeAPIError, TypeSafeAPITimeoutError, TypeSafeAPIConnectionError,
    TypeSafeRateLimitError, TypeSafeAuthenticationError, TypeSafeAPIResponseValidationError)

AsyncTypeSafeClient(*, api_key: str|None=None, model: str|None=None, retry: RetryPolicy|None=None,
    timeout: float|httpx2.Timeout|None=None, headers=None, transport=None, http_client=None,
    base_url: str|None=None, compression: Literal['zstd', False]|None=None)

await client.system_one(state: Content, questions: Mapping[str, Noul|Choice|Score|Box|...], *,
    model=None, assets=None, retry: RetryPolicy|None=None, timeout=None,
    extra_headers=None, extra_body=None, response_model=None) -> SystemOneResponse

RetryPolicy(max_retries=2, backoff_initial=0.5, backoff_max=5.0, backoff_jitter=0.25,
    http_statuses=..., respect_retry_after=True, api_connection_error=True,
    api_timeout_error=True, exceptions=..., predicate=None, timeout=30.0)

Choice(*, instructions: Content|None=None, criteria: Mapping[str, Content|None])
Score(*, instructions: Content|None=None, criteria: Sequence[Content])   # min_len 1
Noul(*, instructions: Content|None=None, criteria: NoulCriteria|None=None)
```

⚠ **SDK defaults are unsafe for a hot path.** The defaults (30 s timeout, 2 retries, 5 s backoff) can block a decision for over 60 s. The Reflex adapter MUST pass `RetryPolicy(max_retries=0, timeout=1.2)` and wrap the call in its own `asyncio.wait_for(…, 1.5)`.

**Live verification (rev 2, 2026-12-05, from the dev PC in the UK; synthetic snapshot from §4.1; `model="jev-1.14.0"`; `RetryPolicy(max_retries=0, timeout=3.0)`):**

| Measurement | Result |
|---|---|
| `GET /v1/models` | lists aliases only: `jev-latest` (released 2026-10-22), `jev-preview`. A pinned `model="jev-1.14.0"` request is accepted and the response echoes `"model": "jev-1.14.0"` ✅ |
| Latency, full 5-question call, 15 runs after warm-up | **p50 144 ms, max 177 ms** (range 129–177 ms) ✅ well inside the 1.5 s budget |
| `input_tokens`, full call | **1,063** (constant across runs) |
| `input_tokens`, 5 questions + near-empty state | 650 → **question definitions cost ≈ 650 tokens** |
| **Snapshot state tokens** | **≈ 413 → OVER the 400 budget** ❌. 590 chars / 413 tok = **1.43 chars per token**. Numeric JSON tokenises roughly 2× worse than rev 1 assumed (2.75). Fix in §4.1. |
| Output | `output_tokens: 160` (free) |
| Cost per call | 1,063 × $0.042/M ≈ **$0.000045** |
| **Determinism** | ❌ **Not deterministic.** Three identical direction-only calls returned `{long .32, short .32, flat .36}`, `{.25, .37, .38}` and `{.31, .36, .33}`. **The argmax changed between calls.** Fix: ensemble sampling (§3). |
| Response shape | exactly as documented: Choice → `choice/confidence/probabilities`; Score → `score/confidence/legend/probabilities` (keys `"0".."3"`); Noul → `noul`. Probabilities are 2-dp rounded and sum to 1.00. |

### 1.3 AgenKit (agenkit.xyz)

AgenKit is **not a runtime SDK or agent framework.** It is a paid subscription "AI engineering team" kit installed into coding harnesses such as Claude Code: 11 agents, process skills, and a `/agenkit` command that runs brainstorm → architecture → plan → test-first build → review → ship with approval gates. It also ships an LLM-free local code index (`agenkit memory`). Pricing: $15/mo ($3.79 founding offer), license key required. No PyPI package or Python API exists. Nothing in the trading runtime depends on it.

**Assessment:** its workflow duplicates CLAUDE.md's 6-phase gate discipline and the `superpowers` plugin already installed here. Recommendation: **optional, not required.** If you want it anyway, the exact steps (from agenkit.xyz/docs) are:

```bash
export NODE_OPTIONS=--use-system-ca             # required on this machine (TLS interception)
npx agenkit activate <license-key>              # validates + stores license locally
npx agenkit install engineering-kit             # auto-detects harness; or --harness <name> (name list: run `agenkit --help`)
git status                                      # review what landed in .claude/{agents,skills,commands}; check for collisions with existing skills
echo ".agenkit/memory/codemap.json" >> .gitignore
npx agenkit memory build                        # local code index
# then in Claude Code: /agenkit
```

**Rev 2: installed at operator request.**
- `npx agenkit@1.4.0 activate …` succeeded: license valid until 2027-12-05, stored at `%APPDATA%\agenkit\config.json`.
- `npx agenkit@1.4.0 install engineering-kit` installed **engineering-kit 2.2.0** for Claude Code.
- Added: `.claude/agents/` (11 agents: conductor, backend-architect, code-reviewer, context-engineer, data-engineer, debugger, frontend-engineer, infra-devops-engineer, perf-observability-engineer, security-engineer, test-engineer), `.claude/commands/agenkit.md`, 15 skills under `.claude/skills/`, `AGENTS.md`, `agenkit.lock.json`.
- No tracked file was modified. No hooks or `settings.json` were added.

Notes from the post-install audit:
- **Duplicate skill names.** Fourteen of the kit's skills (`brainstorming`, `writing-plans`, `test-driven-development`, `systematic-debugging`, etc.) share names with the globally installed `superpowers` plugin. Project-scoped versions will compete with the plugin versions. Pick one workflow per phase to avoid conflicting instructions.
- **Hazard.** `.claude/skills/systematic-debugging/references/root-cause-tracing.md:106` shows `rm -rf .git` in a test-pollution bisect example. It is harmless as documentation, but it would wipe this repo's history if an agent ran it in the project root. Never execute it here.
- `AGENTS.md` asks agents to run `agenkit memory build`. It is deferred until there is code to index; the repo currently holds only specs.
- `agenkit memory` writes `codemap.json`, which belongs in `.gitignore`. That entry will be added when `.gitignore` is committed.

### 1.4 Consequence for CLAUDE.md "never fabricate SDK imports"

- Jev: the real SDK exists. It will be wrapped behind a `ReflexClient` `Protocol`, with a deterministic `RuleBaselineReflex` as the reference implementation. That baseline doubles as the control arm for evaluating edge.
- Exchange: wrapped behind an `ExchangeAdapter` `Protocol`, with `PaperExchange` as the reference implementation.

---

## 2. Operational Targets

### 2.1 Venue — **operator decision required (rev 2: operator is in the UK, Northern Ireland)**

**Primary-source findings (fetched 2026-12-05). These are facts, not legal advice:**

- **FCA retail crypto-derivatives ban.** In force since 6 Jan 2021 (FCA press release, 6 Oct 2020; PS20/10). It bans "the sale, marketing and distribution to all retail consumers of any derivatives … that reference unregulated transferable cryptoassets" by firms "acting in, or from, the UK". The FCA's 2025 proposal to lift the ban on crypto ETNs explicitly states that "the FCA's ban on retail access to cryptoasset derivatives will remain in place." Northern Ireland is covered as part of the UK.
- The rules are addressed to **firms**. The text found does not describe a prohibition on individuals trading on their own account. But **no compliant firm will offer you perps as a retail client**, and any venue that does is outside UK investor protection.
- **Kraken** (support article, updated 2026-10-23): "only persons who have been categorised as Professional Clients can trade crypto asset derivatives in the UK." The Elective Professional route requires 2 of 3 criteria, including ≥10 leveraged trades per quarter over 4 quarters, plus a qualitative assessment. Derivatives are provided by a Bermuda-licensed entity and are "not … covered by investor protection measures in the UK".
- **Binance**: the en-GB site shows spot and margin, no futures, and the footer reads "Neither the firm nor investments in cryptoassets are regulated by the UK Financial Conduct Authority".
- **Hyperliquid**: the terms page is client-rendered and could not be read. Whether the UK is a restricted jurisdiction under its terms is **[UNVERIFIED]**. You would need to read https://app.hyperliquid.xyz/terms in a browser yourself.
- **Coinbase, Bybit, OKX**: UK derivatives eligibility **NOT FOUND** (pages unreachable or silent).

**Options:**

| Option | What it means for the system |
|---|---|
| **A. Spot, long-only, UK-available exchange** (e.g. Kraken or Coinbase spot; FCA registration and API access to be verified in Phase 2) **[RECOMMENDED]** | Inside the rules. Executed directions are `{long, flat}` (a model `short` means exit/stay flat). No leverage, liquidation or funding cost. Perp funding/OI from **public** market data can still be used as read-only features. **⚠ Spot taker fees at low tiers are much higher than perp fees [UNVERIFIED].** The 5 m / 1 h bracket in §2.3 probably cannot survive them, so §2.2–2.3 must be re-derived from verified fees: maker-only entries and/or a 1 h decision clock with multi-hour holds. |
| B. Kraken Futures as an Elective Professional Client | Keeps the perp design unchanged, but you must qualify (2 of 3 criteria plus an assessment), and you give up retail protections. |
| C. Hyperliquid perps as a self-directed DeFi user | The original design. Terms status is **unverified** and there is no UK investor protection. Your own legal/regulatory decision; I can't confirm it is permitted. |

**DECISION (operator, rev 2): Paper only for now.** The live venue is deferred to before Phase 6.
- Build is **venue-agnostic**: `ExchangeAdapter` Protocol + `PaperExchange` only. No live adapter is written until a venue is chosen.
- Market data comes from **public, unauthenticated feeds**. Reading public data carries no trading eligibility issue. The specific feed is chosen in Phase 2 (ADR-0001 is renamed "market-data source"), preferring one that provides L2 + trades + candles + perp funding/OI.
- **Costs are a scenario, not a constant.** `config/cost_scenarios.toml` defines `uk_spot_taker`, `uk_spot_maker` and `perp_taker`, each with fees/slippage verified from primary sources in Phase 2. The Phase 4a edge report evaluates the Jev arm under **all three**. The live-venue choice (A/B/C above) then becomes an evidence-based decision: if edge only survives perp costs, options A and B/C differ materially.
- Paper mode simulates both long and short. A `long_only` flag (MUST be on for a spot venue) drops shorts at gate G4 so their paper results can be compared.

The table below (rev 1) is retained for reference only.

| | **Hyperliquid perps [DEFAULT]** | Binance USDⓈ-M perps (alternative) |
|---|---|---|
| SDK | `hyperliquid-python-sdk` 0.24.1 (official) | `python-binance` (already installed) / `ccxt` |
| Test env | Public testnet [UNVERIFIED — confirm Phase 2] | Futures testnet [UNVERIFIED — confirm Phase 2] |
| Key safety | API "agent wallet" can trade but not withdraw [UNVERIFIED] | API key with withdrawals disabled + IP whitelist |
| Data | WS `l2Book`, `trades`, `candle`; on-chain transparency | Deeper book, longer data history |
| Fees / funding | **[UNVERIFIED — config placeholders until confirmed from venue fee schedule]** | same |
| Eligibility | **Access is restricted in some jurisdictions** | **Binance.com unavailable to US residents** |

**You must confirm you are legally eligible to trade derivatives on the chosen venue from your jurisdiction.** I cannot determine this. The architecture is venue-agnostic (`ExchangeAdapter`), so this choice only decides which concrete adapter gets built first.

**Instruments [DEFAULT]:** BTC and ETH perpetuals only. Deepest liquidity, least toxic flow. More assets only via a candidate proposal.

### 2.2 Cadence & wake-up filter [DEFAULT]

- **Ingestion:** WS L2 book (top 20 levels), trades, 1 m candles, funding/OI/mark polled every 15 s.
- **Decision clock:** **5 m candle close** (UTC-aligned, `[open, open+5m)`). 1 m is rejected: with round-trip costs of roughly 8–12 bp, edge on 1 m bars is very unlikely to survive costs.
- **Wake-up filter** (deterministic, `src/state/wakeup.py`). The Reflex is called at a 5 m close only if the snapshot is valid **and** at least one trigger fires:

| Trigger | Condition [DEFAULT] |
|---|---|
| Return shock | `abs(r_5m) ≥ 1.5 × σ(r_5m, 288 bars)` |
| Volume shock | `vol_z ≥ 2.0` |
| Vol regime shift | `rv_ratio` crosses 0.7 or 1.5 since the last call |
| Book shift | `abs(obi_l5_d5m) ≥ 0.30` **and** `depth_l5_vs_7d < 0.7` |
| Funding/OI | `abs(fund_z_7d) ≥ 2.0` or `abs(oi_d1h_pct) ≥ 2.0` |
| In position | every bar while a position is open |
| Heartbeat | ≥ 60 min since the last call (keeps the regime fresh and samples calibration data) |

  The filter is suppressed (no call) when the mode is `HALTED` / `PAUSED_DAILY`, data is stale, or the symbol is flat and in cooldown.
- Note: OBI is predictive on a **seconds** horizon, not 5 minutes. It is used here only as a toxicity/liquidity feature and a compound trigger, not as a standalone 5 m signal.
- Intra-bar risk (stop-loss, liquidation buffer, kill switch) is **purely deterministic code** on every tick. The Reflex is never in that loop.

### 2.3 Trade structure [DEFAULT]

- Every entry is a **bracket**, set by code at entry time:
  - Stop distance `s = 1.5 × ATR14(5m)`, clipped to `[25 bp, 250 bp]`.
  - Take-profit `t = 2.0 × s`.
  - Time stop `H = 12 bars (1 h)`.
  - Stop and TP are exchange-side, reduce-only.
- The Reflex decides only **whether to enter and which side**, plus a **close** signal when an open position's `direction` flips with `confidence > 0.80`. Close is reduce-only. There is no same-bar reversal.
- One position per symbol, no pyramiding.

### 2.4 Calibrated probability → fractional Kelly

Jev's `confidence` is **not** a win probability (§1.2), so the system uses two separate numbers:

1. **Gate input:** `confidence` = Jev's Choice confidence on `direction` (n = 3). The CLAUDE.md gate `confidence > 0.80` therefore means `p_max > 0.8667`.
2. **Sizing input:** `p_cal` = calibrated P(TP is hit before SL within H bars | decision).
   - Fit offline by `src/review/calibrate_fit.py` using **isotonic regression** on `x = p_dir` (Jev probability of the chosen side).
   - Stratified by regime when a regime has `n ≥ 150` labelled samples; pooled otherwise.
   - Shrunk toward a pessimistic prior: `p_cal = (n_b·p̂_b + m·p0) / (n_b + m)`, with `m = 50`, `p0 = 0.45` [DEFAULT].
   - Labels come from **every** non-flat Reflex decision (shadow brackets simulated on subsequent data in the offline review), not only from executed trades. This collects calibration data roughly 10× faster.
   - Artifact: `config/calibration/<model_id>/<YYYY-MM-DD>.json` (versioned and hashed). Activated only through the candidate process.

**Payoff ratio net of costs.** `c` = round-trip cost fraction: entry fee + exit fee + 2 × slippage estimate + expected funding over H.

```
b        = (t − c) / (s + c)
f*       = p_cal − (1 − p_cal) / b                       # Kelly fraction of equity to RISK (loss = 1R)
p_be     = 1 / (1 + b)                                   # breakeven win rate
require  p_cal ≥ p_be + 0.03   and   f* > 0              # edge buffer [DEFAULT]
f        = KELLY_MULT × f*        with KELLY_MULT = 0.25 # MUST NOT exceed 0.25
risk_frac= min(f, MAX_RISK_PER_TRADE)                    # 0.5 % [DEFAULT]
notional = risk_frac × equity_eff / (s + c)
notional = min(notional, per-symbol cap, gross cap, leverage cap); floor to lot size; < min notional → no trade
equity_eff = min(account_equity, LIVE_MAX_EQUITY_USD) in LIVE
```

Worked example with **hypothetical** costs (not venue data): ATR = 28 bp → `s = 42 bp`, `t = 84 bp`, `c = 11 bp`. Then `b = 73/53 = 1.38` and `p_be = 0.42`. At `p_cal = 0.50`: `f* = 0.137`, quarter Kelly gives `0.034`, and the 0.5 % cap binds. In practice **the risk cap binds almost always**, so Kelly acts mainly as an edge filter and a size reducer near breakeven. That is acceptable, but it should not be described as "Kelly-sized".

**Cold start** (no calibration artifact, or `n < 300` resolved samples):
- PAPER uses a fixed `risk_frac = 0.10 %` to collect data.
- **LIVE refuses to start.**

---

## 3. Typed Contracts (`specs/schemas.py` in Phase 2 — exact content)

Pydantic v2, `strict=True`, `extra="forbid"`, `frozen=True`. JSON Schema is exported to `specs/reflex_decision.schema.json` and `specs/snapshot.schema.json`.

```python
from __future__ import annotations
from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, model_validator, AwareDatetime

STRICT = ConfigDict(strict=True, extra="forbid", frozen=True)

class Regime(StrEnum):
    TRENDING = "trending"; MEAN_REVERTING = "mean_reverting"; HIGH_VOL = "high_vol"; CRISIS = "crisis"

class Direction(StrEnum):
    LONG = "long"; SHORT = "short"; FLAT = "flat"

class RiskState(StrEnum):
    SAFE = "safe"; CAUTION = "caution"; DANGER = "danger"

class ReflexRaw(BaseModel):
    """Unmapped model output, kept for calibration and audit. Never read by the risk engine."""
    model_config = STRICT
    regime_probs: dict[Regime, float]
    direction_probs: dict[Direction, float]
    direction_confidence_vendor: float = Field(ge=0, le=1)   # Jev's reported value
    toxic_noul: float = Field(ge=0, le=1)
    setup_score: float = Field(ge=0, le=3)                   # Jev expected level index
    setup_probs: list[float] = Field(min_length=4, max_length=4)
    risk_probs: dict[RiskState, float]
    # ensemble (rev 2): all prob fields above are means over the successful samples
    samples_requested: int = Field(ge=1)                     # K
    samples_ok: int = Field(ge=0)                            # < 3 → fallback, never reaches here
    direction_pmax_std: float = Field(ge=0)                  # instability of the chosen side
    latency_ms: int = Field(ge=0)                            # wall time of the whole ensemble
    input_tokens: int = Field(ge=0)                          # summed over samples

class ReflexDecision(BaseModel):
    model_config = STRICT
    schema_version: Literal["reflex/1"] = "reflex/1"
    decision_id: UUID
    snapshot_id: str = Field(pattern=r"^[0-9a-f]{64}$")      # sha256 of canonical snapshot bytes
    symbol: str                                              # internal only; never sent to the model
    as_of_ts: AwareDatetime                                  # bar close (UTC)
    decision_ts: AwareDatetime                               # when the decision object was built
    source: Literal["jev", "rule_baseline", "fallback"]
    model_id: str | None                                     # pinned, e.g. "jev-1.14.0"; never an alias
    # --- the six judged fields ---
    regime: Regime
    direction: Direction
    confidence: float = Field(ge=0.0, le=1.0)
    toxic_flow: bool
    setup_quality: int = Field(ge=0, le=3)
    risk_state: RiskState
    raw: ReflexRaw | None                                    # None iff source == "fallback"

    @model_validator(mode="after")
    def _invariants(self) -> "ReflexDecision":
        if self.decision_ts < self.as_of_ts:
            raise ValueError("causality: decision_ts < as_of_ts")
        if self.source == "fallback":
            if not (self.direction is Direction.FLAT and self.confidence == 0.0 and self.toxic_flow
                    and self.setup_quality == 0 and self.risk_state is RiskState.DANGER
                    and self.regime is Regime.CRISIS and self.raw is None):
                raise ValueError("fallback decision must be the canonical fail-closed HOLD")
        elif self.raw is None:
            raise ValueError("non-fallback decision requires raw output")
        if self.source == "jev" and (self.model_id is None or "latest" in self.model_id or "preview" in self.model_id):
            raise ValueError("jev decisions must carry a pinned model_id")
        return self
```

**Ensemble sampling (rev 2, MUST).** Jev is non-deterministic (§1.2): the argmax flipped across identical calls.
- Each decision issues **K = 5 identical `system_one` calls concurrently** [DEFAULT K]. Measured cost ≈ $0.00023 per decision; latency ≈ the slowest of 5 parallel calls (~200 ms expected).
- `ReflexRaw` stores the **element-wise mean** of the K probability vectors (and of the K `noul` values). All mapping rules below run on the means.
- `confidence` is computed from the mean `direction_probs`.
- Also stored: `direction_pmax_std` = std of the chosen side's probability across the K samples. If `direction_pmax_std > 0.08` [DEFAULT], the decision is forced to `direction=flat` (unstable judgement) and logged.
- **K < 3 successful responses within the 1.5 s budget → fallback HOLD.**
- Every individual response is persisted keyed by `(snapshot_id, question_set_version, model_id, sample_idx)`. This makes audits and backtests reproducible from cache, since the model itself is not reproducible.
- Per-org rate limits (console-only) must allow 5 × wake-ups × symbols per bar. To be confirmed in Phase 2.

**Jev question set → field mapping (deterministic, `src/reflex/mapper.py`).** The questions are sent in each ensemble call; instruction texts are frozen and versioned in `src/reflex/questions.py`.

| Field | Jev question | Mapping rule (fail-safe asymmetric) [DEFAULT thresholds] |
|---|---|---|
| `regime` | Choice {trending, mean_reverting, high_vol, crisis} | `crisis` if `P(crisis) ≥ 0.25`, else argmax |
| `direction` | Choice {long, short, flat}, horizon = next 1 h | argmax |
| `confidence` | (derived) | `(p_max − 1/3)/(2/3)` recomputed locally from `direction_probs`. If it differs from the vendor value by more than 1e-3 → malformed → fallback |
| `toxic_flow` | Noul "order flow is toxic / adversely informed" | `True` if `noul ≥ 0.30` (uncertainty counts as toxic) |
| `setup_quality` | Score [none, weak, valid, strong] → levels 0–3 | largest `k` with `Σ_{i≥k} P(i) ≥ 0.60` (conservative quantile, not the mean) |
| `risk_state` | Choice {safe, caution, danger} | `danger` if `P(danger) ≥ 0.25`; else `caution` if `P(caution)+P(danger) ≥ 0.50`; else `safe` |

**Fallback HOLD** (timeout, any SDK error, schema violation, probability sums outside [0.99, 1.01], or a non-finite value): `source="fallback"`, `regime=crisis`, `direction=flat`, `confidence=0.0`, `toxic_flow=True`, `setup_quality=0`, `risk_state=danger`, `raw=None`. Analytics exclude `source=fallback` from regime statistics.

---

## 4. State Snapshot (<400 tokens) & Causal Rules

### 4.1 Model-visible snapshot `snap/1` (exact key order, units, precision)

The model sees **no symbol, no absolute timestamps, and no absolute prices**, only relative features. This prevents the model from recognising historical episodes during backtests (memorisation leakage) and lets BTC/ETH share one calibration.

```json
{"v":"snap/1","bar":"5m","sess":"us","wknd":0,
 "px":{"r_5m_bp":-12.4,"r_1h_bp":38.1,"r_4h_bp":95.0,"r_24h_bp":210.5,"vs_vwap24_bp":44.2,"vs_ema50_bp":31.0,"ema20_slope_bp":4.1},
 "vol":{"rv_1h_ann_pct":41.2,"rv_24h_ann_pct":48.9,"rv_ratio":0.84,"atr14_bp":28.5,"range_pctl_30d":0.62},
 "flow":{"spread_bp":0.9,"obi_l5":0.18,"obi_l5_d5m":-0.07,"depth_l5_vs_7d":1.05,"taker_buy_5m":0.47,"trades_z":0.6,"vol_z":0.9,"big_prints_5m":1},
 "deriv":{"fund_8h_bp":1.1,"fund_z_7d":0.4,"oi_d1h_pct":0.8,"oi_d24h_pct":3.2,"basis_bp":2.5},
 "pos":{"side":"flat","upnl_r":0.0,"bars_held":0}}
```
*(Values above are synthetic examples, not market data.)*

| Key | Definition | Unit / precision / clip |
|---|---|---|
| `sess` | UTC hour of `as_of_ts`: 00–07 `asia`, 08–13 `eu`, 14–23 `us` | enum |
| `wknd` | Saturday/Sunday UTC | 0/1 |
| `r_{5m,1h,4h,24h}_bp` | log return close→close over closed 5 m bars, ×1e4 | 1 dp, clip ±9999 |
| `vs_vwap24_bp`, `vs_ema50_bp` | (close − ref)/ref ×1e4; VWAP over 288 closed bars; EMA50 on 5 m closes | 1 dp |
| `ema20_slope_bp` | (EMA20_t − EMA20_{t−5})/EMA20_{t−5}/5 ×1e4 | 1 dp |
| `rv_1h_ann_pct`, `rv_24h_ann_pct` | std of 1 m log returns over 60 / 1440 closed 1 m bars × √525600 × 100 | 1 dp |
| `rv_ratio` | rv_1h / rv_24h | 2 dp |
| `atr14_bp` | ATR14 on 5 m bars / close ×1e4 | 1 dp |
| `range_pctl_30d` | percentile of trailing-24 h high-low range within the trailing 30 d distribution | 2 dp, [0,1] |
| `spread_bp` | median (ask−bid)/mid over the 60 s before `as_of_ts` | 1 dp |
| `obi_l5` | (Σbid_sz − Σask_sz)/(Σbid_sz + Σask_sz), top 5 levels, time-weighted over the 60 s before `as_of_ts` | 2 dp, [−1,1] |
| `obi_l5_d5m` | `obi_l5` − value at `as_of_ts − 5m` | 2 dp |
| `depth_l5_vs_7d` | L5 notional depth / median of the trailing 7 d | 2 dp |
| `taker_buy_5m` | taker-buy volume / total volume in the bar | 2 dp |
| `trades_z`, `vol_z` | z-score of bar trade count / volume vs the trailing 288 bars | 1 dp, clip ±9.9 |
| `big_prints_5m` | trades in the bar above the trailing-7 d 99th percentile size | int, clip 99 |
| `fund_8h_bp` | latest published/predicted funding, normalised to 8 h | 2 dp |
| `fund_z_7d` | z vs trailing 7 d | 1 dp, clip ±9.9 |
| `oi_d1h_pct`, `oi_d24h_pct` | OI % change | 1 dp |
| `basis_bp` | (mark − index)/index ×1e4 | 1 dp |
| `pos.*` | own position side, unrealised PnL in R multiples, bars held | enum / 2 dp / int |

Account state (equity, drawdown, daily PnL) is **deliberately excluded**. Risk belongs to code, and feeding it to the model invites it to act as a risk manager.

**Serialisation (`src/state/serializer.py`):**
- `json.dumps(obj, separators=(",",":"), ensure_ascii=True)` with the fixed key order above.
- Every float is rounded to its specified precision; `-0.0` is normalised to `0.0`.
- Any NaN/Inf/missing value → the snapshot is **INVALID** → no call.
- `snapshot_id = sha256(bytes)`.
- **Token budget (rev 2, corrected from measurement).** Jev counted **413 tokens for the 590-char example (1.43 chars/token)**. Rev 1's 1,100-char cap (assuming 2.75 chars/token) would have allowed ~770 tokens and is withdrawn.
  - New rule: budget **≤ 360 state tokens** (10 % headroom under 400).
  - Fewer digits: all `*_bp` values become **integers**, except `spread_bp` (1 dp); `*_pct` values 1 dp; ratios 2 dp; z-scores 1 dp.
  - Drop low-value keys from the model-visible snapshot: `v`, `bar` and `wknd` move to the envelope; `r_24h_bp` is dropped (redundant with `vs_vwap24_bp`).
  - Hard cap **500 serialised chars**. Phase 2 measures the trimmed snapshot's real token count (full state vs empty state, as above) and records the chars-per-token ratio in `config/reflex.toml`.
  - A recorded-response test fails CI if any production snapshot exceeds 360 measured tokens.

### 4.2 Envelope (code-only, never sent)

```python
class SnapshotEnvelope(BaseModel):
    model_config = STRICT
    schema_version: Literal["envelope/1"] = "envelope/1"
    snapshot_id: str
    symbol: str
    as_of_ts: AwareDatetime                      # = 5 m bar close T
    built_ts: AwareDatetime                      # local wall clock when serialisation finished
    feature_event_ts: dict[str, AwareDatetime]   # latest source event time used per feature
    feature_recv_ts: dict[str, AwareDatetime]    # local receive time of that event
    max_staleness_ms: int
    data_gaps: int
    serialized: str                              # exact bytes sent (≤ 1100 chars)
```

### 4.3 Causal timestamp rules (MUST; enforced by `src/state/causal.py` `CausalGuard` and tests)

1. **Two clocks.** Every datum carries `event_ts` (exchange time) and `recv_ts` (local receive time, monotonic-anchored UTC). In replay, `recv_ts = event_ts + simulated_latency`.
2. **As-of rule:** for every feature, `event_ts ≤ as_of_ts` **and** `recv_ts ≤ built_ts ≤ decision_ts`. Formally `feature_timestamp ≤ decision_timestamp`, checked per feature, not just for the max.
3. **Bars are half-open** `[open, open+Δ)`, labelled by **open** time, and usable only if `open + Δ ≤ as_of_ts` **and** the close event was received. The in-progress bar is never used. A higher timeframe (1 h, 4 h) is built only from fully closed 5 m bars.
4. **Rolling windows** (σ, z-scores, percentiles, 7 d medians) end at the last closed bar. The current value is never part of its own normalisation window if that would include future bars.
5. **Order book features** use only book states with `event_ts ≤ as_of_ts`. Time-weighting covers `[as_of_ts − 60s, as_of_ts]`.
6. **Funding / OI / mark** use the latest published value with `event_ts ≤ as_of_ts`. "Predicted funding" is allowed only as the value published at that time.
7. **Fills (paper and replay):** an order decided at `decision_ts` cannot fill before `decision_ts + exec_latency` (default 250 ms). It fills against the book state at that later time. Never fill at the bar close price.
8. **Staleness:** the snapshot is INVALID if book/trades age > 5 s, candles miss the close event, or funding/OI age > 120 s.
9. **Clock discipline:** at startup and every 10 min, compare the local clock with exchange server time. If skew > 500 ms → `DEGRADED` (no new entries).
10. **Calibration labels** are computed only offline (`src/review/`), never inside the runtime process. Runtime code has no access to post-`as_of_ts` data by construction: the replay engine feeds events through the same interface as live.

**Required tests:**
- Property test: random event streams → assert `CausalGuard` rejects any snapshot whose features reference `event_ts > as_of_ts`.
- Mutation test: inject one future tick → serialised bytes MUST change OR the build MUST raise.
- Replay determinism: the same event log produces the same snapshot hashes.
- Off-by-one: resampling at exact boundary timestamps.

---

## 5. Hard Risk Layer (`src/risk/`, code-only, model cannot override)

### 5.1 Limits

| Limit | Value | Status | Action on breach |
|---|---|---|---|
| Max portfolio drawdown from equity high-water mark (incl. unrealised) | **15 %** | MUST (CLAUDE.md) | `HALTED`: cancel all orders, flatten (reduce-only), write kill-switch file, require manual reset |
| Drawdown soft tier 1 | 5 % | [DEFAULT] | `risk_frac` × 0.5 |
| Drawdown soft tier 2 | 10 % | [DEFAULT] | `PAUSED_REVIEW` (no new entries until operator ack) |
| Max daily loss (from equity at 00:00 UTC) | **3 %** | [DEFAULT] (CLAUDE.md requires it exists) | flatten, `PAUSED_DAILY` until next 00:00 UTC |
| Max risk per trade (loss at stop incl. costs) | **0.5 % equity** | [DEFAULT] | size reduced to cap |
| Kelly multiplier | **0.25** (ceiling) | MUST | config > 0.25 → startup fails |
| Max notional per symbol | 1.0 × equity_eff | [DEFAULT] | size reduced |
| Max gross notional | 1.5 × equity_eff | [DEFAULT] | size reduced / reject |
| Max leverage (venue setting) | 3× | [DEFAULT] | startup sets it; mismatch → `HALTED` |
| Liquidation buffer | stop must be ≥ 3× closer than liquidation price | [DEFAULT] | reject |
| Max concurrent positions | 2 (one per symbol) | [DEFAULT] | reject |
| Max entries / day | 12 | [DEFAULT] | reject |
| Cooldown | 3 bars after any loss; 60 min after 3 consecutive losses | [DEFAULT] | reject |
| Spread at execution | ≤ 3 bp (fresh book re-check) | [DEFAULT] | reject |
| Order rate | ≤ 1 order/s/symbol; idempotent client order IDs | [DEFAULT] | queue/reject |
| Protective stop | MUST exist exchange-side within 2 s of fill | MUST | if placement fails → flatten immediately |
| LIVE capital cap | `LIVE_MAX_EQUITY_USD` (required in LIVE) | MUST (proposed) | sizing uses min(equity, cap) |

All checks run in `RiskEngine.authorize(decision, envelope, portfolio) -> Authorization | Rejection` **before** any order payload object can be constructed. `OrderPayload` construction requires a non-forgeable `Authorization` token (a type only `RiskEngine` can create; enforced by a test).

### 5.2 Pre-trade gate order (deterministic; first failure recorded with a reason code)

```
G0  mode ∈ {PAPER_RUNNING, LIVE_RUNNING}  and kill switch NOT tripped
G1  envelope valid, causal, fresh
G2  decision.source == "jev"                    (fallback / rule_baseline → no trade in LIVE*)
G3  ESCALATION: confidence < 0.60 OR regime == crisis  → BLOCK + EscalationEvent
G4  direction ∈ {long, short}
G5  confidence > 0.80                           (strict)
G6  setup_quality ≥ 2
G7  toxic_flow == False
G8  risk_state == "safe"  AND  code_risk_state == "safe"   (most-severe-wins)
G9  no open position in symbol; cooldowns clear; entries_today < cap
G10 daily-loss / drawdown tiers permit entry
G11 calibration: p_cal ≥ p_be + 0.03 and f* > 0
G12 sizing caps, lot/min-notional, leverage, liquidation buffer
G13 fresh book: spread ≤ 3 bp, L5 depth ≥ 5 × order notional
→ Authorization(order spec)  → OrderManager
```
\* In PAPER, `rule_baseline` may run as a parallel shadow arm for comparison. It never routes orders in LIVE.

`code_risk_state` is computed deterministically: `danger` if any DD tier ≥ 2, daily loss ≥ 2 %, or data `DEGRADED`; `caution` if DD tier 1 or after 2 consecutive losses; else `safe`.

### 5.3 Escalation rules

| Trigger | Action | Severity |
|---|---|---|
| `confidence < 0.60` | block, log `EscalationEvent(kind="low_confidence")` | info (batched) |
| `regime == crisis` | block entries; open positions: tighten stop to breakeven-or-better if in profit, otherwise keep stop | warn |
| Fallback decision (timeout/error/malformed) | hold, log | warn; **≥ 3 consecutive → `DEGRADED`** |
| `risk_state == danger` | block | warn |
| Kill switch tripped / DD 15 % / reconciliation mismatch / leverage mismatch | `HALTED` | **critical → operator notification** |
| Daily loss hit | `PAUSED_DAILY` | critical |
| Rolling 7 d Brier of `p_cal` worse than climatology baseline | flag for Brain review | warn |

`0.60 ≤ confidence ≤ 0.80` is a plain "no trade" (`G5`), **not** an escalation.

Escalations are written to `logs/escalations/YYYY-MM-DD.jsonl`, de-duplicated per (symbol, kind) per hour, and reviewed in batch by the overnight post-mortem. Only *critical* events notify the operator (channel to be chosen in Phase 2).

---

## 6. Execution State Machine (`src/execution/mode.py`)

```
                 ┌───────────── preflight fail / live guard fail ─────────────┐
BOOT ─▶ PREFLIGHT ─┬─ EXECUTION_MODE=paper ─────────▶ PAPER_RUNNING            ▼
                   └─ EXECUTION_MODE=live & guard ok ▶ LIVE_RUNNING      REFUSED (exit≠0, no orders)

PAPER_RUNNING / LIVE_RUNNING  ⇄  DEGRADED        (auto: stale data, clock skew, ≥3 fallbacks; no new entries; stops still managed)
PAPER_RUNNING / LIVE_RUNNING  ─▶ PAUSED_DAILY    (daily loss) ─▶ back at 00:00 UTC
PAPER_RUNNING / LIVE_RUNNING  ─▶ PAUSED_REVIEW   (DD tier 2) ─▶ back only on operator ack
ANY RUNNING/DEGRADED/PAUSED   ─▶ HALTED          (DD 15 %, kill switch present, reconciliation/leverage mismatch,
                                                  exception in risk layer, live guard fails mid-run)
HALTED ─▶ (terminal)   operator: remove kill-switch file + `python -m app reset --confirm` + restart
```

- **No silent downgrade.** `EXECUTION_MODE=live` with a failed guard → `REFUSED`, exit code ≠ 0. The process does not quietly fall back to paper, because the operator would wrongly believe they are live.
- Unknown or missing `EXECUTION_MODE` → `paper`. Comparison is exact lowercase.

**Live guard `live_guard()`**: evaluated at PREFLIGHT **and** inside `OrderManager.submit()` immediately before every live send.
1. `EXECUTION_MODE == "live"`
2. `LIVE_TRADING_CONFIRMED == "true"` (exact string)
3. Kill switch **armed and not tripped**:
   - `KILL_SWITCH_PATH` set and resolved to an **absolute path anchored to the project root**, not the CWD. The current `./KILL_SWITCH` would be missed by a service started from another directory.
   - Its parent directory exists and is writable (write-probe test).
   - The file does **not** exist.
   - The watcher task is alive (polls every 1 s).
4. `LIVE_MAX_EQUITY_USD` set and > 0
5. Calibration artifact present for the pinned `model_id`, with `n ≥ 300`
6. Venue credentials present; account reconciliation (positions, open orders, leverage) matches local state
7. TLS self-test passes for the venue and Jev endpoints

**Structural separation:** the live venue adapter module is imported and instantiated **only** after `live_guard()` passes. A paper process never constructs it. A test asserts that importing the app in paper mode does not import the live adapter.

**Promotion PAPER → LIVE (operator decision, proposed criteria):**
- ≥ 30 days continuous paper
- ≥ 100 closed paper trades
- Net expectancy after fees, slippage and funding > 0, with the bootstrap 90 % CI lower bound ≥ 0
- Paper max DD < 8 %
- Brier(`p_cal`) better than climatology
- Jev arm beats `rule_baseline` arm net of costs
- Zero open CRITICAL/HIGH findings from `quant-risk-audit`

### 6.1 Paper fill model (`src/execution/paper.py`)
- **Taker orders:** walk the L2 book captured at `decision_ts + 250 ms`, plus a slippage add-on [DEFAULT 1 bp], plus the taker fee.
- **Maker orders:** fill only when a trade prints **through** the price (not merely touches it).
- **Stops:** trigger on mark price; fill at trigger ± 2 × slippage add-on.
- **Funding:** accrued at the venue's funding timestamps on position notional.
- Fees and funding schedule come from `config/venue.toml`. They are **[UNVERIFIED]** placeholders until confirmed from the venue's published schedule in Phase 2.

---

## 7. Six-Phase Build Roadmap

Each phase ends at a gate: the deliverable is presented and work stops until approval.

### Phase 1 — Spec & Tool Verification *(this document)*
- `specs/01_system_spec.md`
- Proposed (not yet applied): CLAUDE.md fixes (§9 items 1, 12), commit `.gitignore`
- **Gate 1**

### Phase 2 — Architecture
- `specs/02_architecture.md`: component diagram, async event loop, process model, data flow, failure domains, deployment target
- `specs/adr/0001-venue.md`, `0002-reflex-jev-mapping.md`, `0003-deployment-host.md`, `0004-package-layout.md`
- `specs/schemas.py` (canonical Pydantic contracts from §3/§4), `specs/reflex_decision.schema.json`, `specs/snapshot.schema.json`
- `config/risk_limits.toml`, `config/venue.toml`, `config/wakeup.toml`, `.env.example`
- `pyproject.toml` (uv; Python 3.12; deps pinned: `typesafe-sdk==0.7.6`, venue SDK, pydantic, httpx, websockets, numpy, `truststore`, pytest, hypothesis, pytest-asyncio)
- Venue fee, funding and testnet facts verified from primary sources and cited
- Live Jev smoke test: latency p50/p95 from the deployment host, `input_tokens` for the snapshot
- **Gate 2**

### Phase 3 — Implementation Plan
- `specs/03_implementation_plan.md`: task DAG, a test list per module (written before code), fixtures, and the replay data plan
- `tests/fixtures/README.md`: recorded event-log format
- **Gate 3**

### Phase 4 — Test-First Build (ordered to fail fast)

**4a — Data & edge falsification (stop here if there is no edge)**
- `src/common/{clock.py, ids.py, events.py, jsonlog.py, config.py}`
- `src/state/ingest/{ws_client.py, rest_backfill.py, recorder.py}`: start recording L2/trades early (historical L2 is likely not freely available, so flow features can only be backtested on data we record)
- `src/state/{bars.py, orderbook.py, features.py, causal.py, wakeup.py, serializer.py}`
- `src/reflex/{protocol.py, questions.py, jev_client.py, mapper.py, fallback.py, rule_baseline.py}`
- `src/backtest/{replay.py, bracket_labeler.py}`
- `src/review/{brier.py, edge_eval.py}`: offline Jev vs rule-baseline vs random, net of costs
- `tests/unit/state/*`, `tests/property/test_causality.py`, `tests/property/test_serializer_budget.py`, `tests/unit/reflex/{test_mapper.py, test_timeout_fallback.py, test_malformed.py}`
- **Gate 4a: edge go/no-go report** (`reports/04a_edge_eval.md`)

**4b — Risk & execution**
- `src/risk/{limits.py, gates.py, kelly.py, calibration.py, kill_switch.py, circuit_breakers.py, engine.py}`
- `src/execution/{protocol.py, paper.py, <venue>.py, order_manager.py, reconcile.py, mode.py}`
- `src/app/{main.py, preflight.py, cli.py}`
- `tests/unit/risk/*` (every limit breach and gate, Kelly edge cases, `Authorization` unforgeability), `tests/unit/execution/*` (idempotency, retries, duplicate-submit, stop-placement failure → flatten), `tests/replay/test_end_to_end_paper.py`, `tests/unit/test_live_guard.py`, `tests/unit/test_paper_never_imports_live.py`

**4c — Review loop**
- `src/review/{analyzer.py, calibrate_fit.py, candidates.py}` → writes only to `candidates/`
- `tests/unit/review/test_never_writes_live_config.py`
- **Gate 4**

### Phase 5 — Adversarial Review
- Run the `quant-risk-audit` skill → `reports/05_adversarial_review.md`
- Patch findings; full `pytest` green; chaos tests (WS drop, Jev 529/timeout storm, clock skew, partial fills)
- **Gate 5**

### Phase 6 — Ship (paper first)
- `specs/06_runbook.md` (start/stop, kill switch, reset, incident playbook), `deploy/ubuntu/` (`tradingagents.service` and `recorder.service` systemd units, env file template, log rotation, NTP check), monitoring/alerts
- Paper soak ≥ 30 days → promotion review against §6 criteria → LIVE at `LIVE_MAX_EQUITY_USD` (operator-set)
- **Gate 6**

---

## 8. Gate 1 Exit Checklist (needs you)

1. ☑ **Venue**: UK/NI → **paper-only, venue-agnostic; live venue deferred to pre-Phase 6**, decided on Phase 4a cost-scenario evidence (§2.1).
2. ☑ Real `TYPESAFE_API_KEY`: smoke test done (§1.2). ⚠ Rotate the key in the TypeSafe console, since it was pasted into chat.
3. ☑ [DEFAULT] values accepted without changes: cadence/wake-up (§2.2), brackets (§2.3), calibration (§2.4), risk limits incl. 3 % daily loss and 5 %/10 %/15 % drawdown tiers (§5.1). *If option A is chosen, §2.2–2.3 will be re-proposed.*
4. ☑ Jev question → field mapping, fail-safe thresholds, **ensemble K = 5**, trimmed snapshot: approved (§3, §4.1)
5. ☑ AgenKit installed (§1.3)
6. ☑ Deployment host: **dev PC (intermittent) now → Ubuntu server for 24/7** (§9 item 10)
7. ☑ CLAUDE.md corrections applied and committed with `.gitignore` (§9 items 1, 11, 12)

**All Gate 1 items are resolved. Phase 2 starts only on explicit operator go-ahead.**

---

## 9. Challenged Assumptions

1. **"Jev / OpenAI-compatible structured output endpoint" is false.** Jev answers typed questions with probability distributions. Code assembles `ReflexDecision`; the model never emits the JSON. CLAUDE.md should be corrected.
2. **`confidence` is not a probability of profit.** Jev's confidence is a dispersion score normalised by the option count. The `> 0.80` threshold means different things for a 3-option and a 2-option question. Kelly sizing therefore uses a separately fitted `p_cal`. Without this split, quarter-Kelly would be fed a number that was never a win rate.
3. **Whether Jev has any edge on numeric microstructure features is unknown.** The docs say it "reads natural-language text" and give no guidance on numeric/tabular state. This is the single largest assumption in the project, so Phase 4a falsifies it first, offline, against a rule baseline, before risk/execution are built. Cost is negligible (~$0.00003/call).
4. **Backtest memorisation.** If the snapshot contained a symbol and date, a model trained on web data could "remember" outcomes. The snapshot is anonymised (§4.1).
5. **Model drift via aliases.** `jev-latest` can change under you and silently invalidate calibration. Decisions must use a pinned `model_id`; a model upgrade requires a new calibration and a candidate review.
6. **SDK defaults** (30 s timeout, 2 retries, up to 5 s backoff) would stall the hot path. Override to no retries plus a 1.5 s hard timeout → fallback HOLD.
7. **Escalation flooding.** `confidence < 0.60` will probably fire on a large share of wake-ups. Treat it as a batched, de-duplicated info event, not a page.
8. **OBI on a 5 m decision clock is a horizon mismatch.** It is kept as a liquidity/toxicity feature only.
9. **"Fractional Kelly" mostly won't bind.** With a 0.5 % per-trade risk cap and plausible `p_cal`, the cap binds first. Kelly works as an edge filter, which is fine but should be stated honestly.
10. **24/7 on a Windows Home laptop inside OneDrive is unsuitable for LIVE.** Problems: sleep, forced update reboots, OneDrive sync locks on logs, and a kill-switch file subject to sync delays/conflicts. Recommendation: develop and paper-trade locally, ideally with the repo outside OneDrive or with `logs/` and `data/` excluded from sync. Run LIVE on a small always-on Linux host; venue-region proximity to be checked in Phase 2.
    **Rev 2 decision:** dev PC while it is on → **Ubuntu server** for 24/7 (systemd service, Phase 6; ADR-0003).
    New consequence: a PC that is only sometimes on creates **data gaps**. Gaps break the 7 d / 30 d rolling windows (§4.1), shadow calibration labels (§2.4) and the 30-day paper soak.
    Proposal: move the **market-data recorder** (`src/state/ingest/recorder.py`, Phase 4a) to the Ubuntu server as soon as it exists, even before the rest of the system runs there. Gap periods are flagged in the envelope (`data_gaps`), and the wake-up filter is suppressed until windows are refilled.
    Code must be OS-portable: `pathlib` everywhere, no Windows-only APIs, CI on Linux.
11. **Relative `KILL_SWITCH_PATH=./KILL_SWITCH`** resolves against the CWD. A service started elsewhere would never see the switch. Anchor it to the project root.
12. **Repo hygiene.**
    - `CLAUDE.md` is double-escaped (`\\#`, `\\\*\\\*`, `&#x20;`), which degrades how it is parsed as instructions.
    - `.gitignore` is untracked.
    - `specs/schemas.py` as the runtime import location is awkward. Phase 2 ADR-0004 will propose making `specs/schemas.py` canonical and installed as a package module, or mirroring it into `src/`.
13. **15 % max drawdown is wide for a first deployment.** Soft tiers at 5 % (halve risk) and 10 % (pause for review) are proposed; the 15 % hard halt is unchanged.
14. **Cold-start calibration.** No `p_cal` exists until data accumulates. Paper trades use a fixed 0.1 % risk; LIVE is blocked until `n ≥ 300` labelled decisions. Shadow-labelling every non-flat decision speeds this up.
15. **`risk_state` from the model duplicates the code's risk state.** It is kept only as an additional veto (most severe wins). It can never relax a code limit.
16. **Gate strictness → trade frequency.** `p_max > 0.867` AND `setup_quality ≥ 2` AND not toxic AND safe may yield very few trades. That is acceptable, but the promotion criteria (≥ 100 trades) may then take months. Measure the gate pass rate in Phase 4a before committing.
17. **Historical L2 data** is likely not freely available [UNVERIFIED], so flow features can't be backtested deeply. Start the recorder early in Phase 4a.
18. **(rev 2) Jev is stochastic.** Identical input produced different argmaxes. A single call is a coin-flip near decision boundaries, hence the K = 5 ensemble plus an instability veto (§3). Backtests can only be reproduced from the response cache, never by re-querying.
19. **(rev 2) The token budget was mis-estimated by about 2×.** Numeric JSON costs ~1.43 chars/token on Jev. The snapshot spec was trimmed; the real count must be re-measured in Phase 2.
20. **(rev 2) UK law reshapes the product.** If you go spot-only (option A), the system becomes long-only and unleveraged, with materially higher costs per trade. The "high-frequency 5 m perp scalper" framing probably does not survive. Re-derive cadence and brackets from verified fees before Phase 2, rather than porting the perp design.
21. **(rev 2) Tax.** UK disposals of cryptoassets are subject to Capital Gains Tax [verify with HMRC guidance / an adviser]. An automated system can generate hundreds of disposals per year. Phase 2 should include a per-fill ledger export (date, asset, quantity, GBP value, fees) suitable for UK record-keeping, including same-day / 30-day matching rules.
