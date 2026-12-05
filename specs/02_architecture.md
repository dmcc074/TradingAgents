# 02 — Architecture (Phase 2)

| | |
|---|---|
| Status | **DRAFT — awaiting operator approval at Gate 2/3** |
| Date | 2026-12-05 |
| Inputs | `specs/01_system_spec.md` rev 2 (Gate 1 approved, `ddde933`) + operator's locked parameters for Gate 2 (§0) |
| Contracts | `specs/schemas.py` (canonical, Pydantic v2) → `specs/reflex_decision.schema.json`, `specs/snapshot.schema.json` |
| Governing skill | AgenKit `architecture-design` (§1.2) |

This document decides **how** the system is structured. Where it changes spec 01, the change is marked **Δ01-n** and listed in §12.

---

## 0. Locked Parameters (operator, Gate 2 input — MUST)

| # | Parameter | Locked value | Implemented in |
|---|---|---|---|
| L1 | Default live venue target | **UK spot, long/flat only.** A model `short` is never executed unless `ALLOW_SHORT_PERPS=true` **and** the active cost profile is a perp profile. Otherwise it is blocked at gate G4 (`G4_SHORT_NOT_ALLOWED`) = hold. | `StrategyConfig`, `risk.gates`, `Settings` validator |
| L2 | Cost profiles kept for Phase 4a | `uk_spot_limit`, `uk_spot_market`, `perps` (§2 ADR-0007) | `CostScenario`, `execution.costs`, `review.edge_eval` |
| L3 | Cadence | 5 m candle close; the Reflex is called **only** when deterministic wake-up thresholds fire | `StrategyConfig.decision_interval_s == 300` (validator), `state.wakeup` |
| L4 | Jev ensemble | **5 calls** per decision. Disagreement rate logged as a first-class metric. **Abstain (`hold`) when consensus < threshold** (`min_direction_consensus = 0.8`, i.e. ≥ 4 of 5 must agree) | `reflex.ensemble`, `reflex.mapper`, `ReflexDecision` validator |
| L5 | Determinism | Jev has **no** `temperature`/`seed` (verified, §1.1) | ensemble + response cache |
| L6 | State snapshot budget | **≤ 360 tokens**, enforced before every call and re-checked against measured usage | `state.serializer`, `SnapshotEnvelope` validator, `reflex.jev_client` |
| L7 | SL/TP | Every entry carries **stop-loss and take-profit computed in Python** (`risk.brackets`). Jev output contains no price fields (schema `extra="forbid"`). | `Authorization`, `OrderManager` |
| L8 | Risk ladder | **3 %** daily loss → flatten + halt until next 00:00 UTC · **5 %** DD → step-down (position caps × 0.5, Kelly 0.25 → **0.125**) · **10 %** DD → **reduce-only** + Brain escalation · **15 %** DD → hard **HALT** + trip `KILL_SWITCH` | `risk.circuit_breakers`, `RiskLimits` validators, `execution.mode` |
| L9 | Services | `src/recorder/` (independent, lightweight, 24/7, Ubuntu **now**) is decoupled from `src/trader/` (PC in dev, Ubuntu systemd in Phase 6) | §3, import-boundary test |
| L10 | Skill governance | explicit superpowers vs AgenKit assignment per phase | §1.2 |

---

## 1. Pre-Architecture Verifications

### 1.1 Does Jev support `temperature=0` or deterministic seeding? **No (verified three ways, 2026-12-05).**

| Check | Result |
|---|---|
| OpenAPI `POST /v1/systemone` (`api.typesafe.ai/openapi.json`) | Request properties are exactly `model`, `state`, `questions`, `assets`. No temperature, seed, top_p, n or sampling field in the request or any question type. No seed or fingerprint in the response. |
| SDK `typesafe-sdk` 0.7.6 source | No sampling or determinism parameter (grep for `temperature\|seed\|top_p\|sampl\|determin`) |
| Live API probe via `extra_body` | `{"temperature": 0}` → **HTTP 400** (`req_01a244138cb37bcb8bc7292bbcdab069`); `{"seed": 42}` → **HTTP 400** (`req_01a244138d1c7770ae778cc1e0dd0fec`). Unknown fields are rejected, not ignored. |
| Vendor self-consistency cookbooks | Jev benchmarked with 15 repeats and no sampling args. Decision-change rates 3.8 % mean / 8.4 % worst (Noul), 4.0 % mean / 6.7 % worst (Choice). |
| Our measurement (trimmed snapshot, 10 identical direction-only calls) | `p_long` mean 0.423, sd 0.021, **pairwise argmax disagreement 0.20** |

**Consequence:**
- K = 5 ensemble with consensus abstention (L4).
- **Ensemble disagreement is a first-class metric** (§7.2): per decision, stored on every `ReflexDecision`, aggregated hourly and daily, alerted on, and used to stratify Brier/edge analysis.
- Reproducibility comes only from the response cache (§5.3), never from re-querying.

**Token budget, measured (live, `jev-1.14.0`).** State tokens = full-call `input_tokens` minus the same question with a near-empty state.

| Snapshot | Spec 01 rev 2 key names | **Short key names (adopted, Δ01-13)** |
|---|---|---|
| typical | 504 chars / 342 tok | **467 chars / 320 tok** |
| volatile (large moves, high vol) | 530 chars / **366 tok ❌ > 360** | **493 chars / 344 tok ✅** |
| max-width (every field at its extreme) | 558 chars / 393 tok | 521 chars / 371 tok → rejected (hold), as intended |

With the rev 2 names, the budget would be breached precisely in volatile markets, so keys are shortened; feature definitions are unchanged.
- The densest measured ratio is 1.404 chars/token. Enforcement uses **1.40**: `MAX_STATE_CHARS = floor(360 × 1.40) = 504`.
- A snapshot over 504 chars raises `TokenBudgetExceeded` → snapshot INVALID → hold. It is never sent.
- At runtime, `JevReflex` measures `state_tokens = input_tokens − question_baseline_tokens`. The baseline is measured once per `(model_id, qset)` at startup with a near-empty state.
- Any decision with measured `state_tokens > 360` → fallback HOLD + warn escalation (fail closed).

### 1.2 Skill governance: superpowers vs AgenKit (L10)

**Finding.** AgenKit engineering-kit 2.2.0 ships 14 process skills that are near-verbatim forks of `superpowers` skills with identical names. They appear twice in this repo: unprefixed project skills (`writing-plans`) and plugin-prefixed skills (`superpowers:writing-plans`).

**Rule:**
1. Any skill that exists in both suites is resolved to the **AgenKit project skill**, invoked by its **unprefixed** name. AgenKit is version-pinned (`agenkit.lock.json`), committed, and travels to the Ubuntu server.
2. `superpowers:*` is used **only** for skills AgenKit lacks.
3. Repo-local domain skills govern their own activities.

| Phase / activity | **AgenKit (engineering-kit)** | **superpowers** | Repo-local domain skill | Output location (overrides skill defaults) |
|---|---|---|---|---|
| 1 Spec | `brainstorming` (done) | — | — | `specs/01_system_spec.md` |
| 2 Architecture | **`architecture-design`** | — | — | `specs/02_architecture.md` |
| 3 Test plan | **`writing-plans`** + **`test-driven-development`** (red stubs) | — | — | `specs/03_test_plan.md`, `tests/` |
| 4 Build | **`using-git-worktrees`** → **`subagent-driven-development`** (or `executing-plans`), **`test-driven-development`**, **`systematic-debugging`**, **`verification-before-completion`** | **`superpowers:dispatching-parallel-agents`** (only for genuinely independent tasks, e.g. 4a feature math vs reflex mapper) | — | `src/`, `tests/` |
| 5 Adversarial review | `requesting-code-review`, `receiving-code-review` | — | **`quant-risk-audit`** (governs) | `reports/05_adversarial_review.md` |
| 6 Ship | **`finishing-a-development-branch`**, `verification-before-completion` | — | — | `deploy/ubuntu/`, `specs/06_runbook.md` |
| Editing repo skills | — | **`superpowers:writing-skills`** | — | `.claude/skills/<repo-local>/` |
| Market research (Brain) | — | — | **`market-research`** | `research/`: owned by the concurrent session; **this build never reads or stages it** |
| Overnight review (Brain) | — | — | **`overnight-postmortem`** (manual only) | `candidates/` |
| Codebase memory | `codebase-memory` (`agenkit memory build`): **deferred.** The indexer would scan `research/` while another session writes there. Enable once that session ends. | — | — | `.agenkit/memory/` (gitignored) |

Never invoked here: `superpowers:{brainstorming, writing-plans, executing-plans, subagent-driven-development, test-driven-development, systematic-debugging, verification-before-completion, requesting-code-review, receiving-code-review, using-git-worktrees, finishing-a-development-branch}`. These are the duplicates.

Optional hardening (not applied): disable the plugin per-project with `.claude/settings.json` `{"enabledPlugins": {"superpowers@claude-plugins-official": false}}`. This would also remove the two superpowers-only skills above, so it is not recommended unless routing collisions persist.

---

## 2. Architecture Decisions (ADRs, inline)

**ADR-0001 Market-data source.**

Live/paper feed and recorder: **Hyperliquid public API** (unauthenticated).
- WebSocket `wss://api.hyperliquid.xyz/ws`: `l2Book` (pushed per block, ≥ 0.5 s apart, ≤ 20 levels/side), `trades`, `candle` (cross-check only).
- `POST https://api.hyperliquid.xyz/info` with `metaAndAssetCtxs` (funding, openInterest, markPx, oraclePx, premium) and `fundingHistory` (≤ 500 rows per call; paginate).
- Documented limits: 10 WS connections, 1000 subscriptions, 2000 msgs/min, REST 1200 weight/min.
- The only free source found with **historical L2** (`s3://hyperliquid-archive`, requester-pays, about monthly, "data may be missing").

Long-history candle backtests: **Binance bulk files** (`data.binance.vision`; spot + USD-M `klines`/`aggTrades`/`trades`; SHA-256 `.CHECKSUM`).

Kraken public feeds (the likely UK spot venue): spot WS v2 `wss://ws.kraken.com/v2` (`book` depth 10–1000 with CRC32 checksum over the top 10, `trade`, `ohlc`). **Added to the recorder as soon as the UK spot venue is confirmed**, so the venue's own book exists before live fills are trusted. Not built in this phase. Note that Kraken Futures WS v1 is deprecated (valid "until 1 March 2027").

**ADR-0002 Reflex = Jev typed questions + K=5 ensemble with consensus abstention.** As spec 01 §3 rev 2 plus L4/L5. Model pinned to `jev-1.14.0`; question set `qset/1`.

**ADR-0003 Deployment & service split (L9).**
- `src/recorder/` is a separate service with a minimal dependency surface: stdlib + `websockets` + `httpx` + `pydantic`. It must **not** import `src.trader`, `src.reflex`, `src.risk`, `src.execution`, `src.state`, `typesafe_sdk` or `numpy` (enforced by test). It is deployed to Ubuntu **now** as `deploy/ubuntu/ta-recorder.service`, part of Phase 4a task 1.
- `src/trader/` runs on the PC during development and moves to Ubuntu systemd in Phase 6.
- The two services share only `src/common` and `src/marketdata`. They communicate **only via event files** (the recorder writes; replay/backtest reads). The trader opens its own live feed connection; it never depends on the recorder process being up.
- `TA_DATA_DIR` defaults to `<project_root>/data`. Preflight **warns** if it resolves inside a OneDrive path. `pathlib` everywhere; no Windows-only APIs; CI on Linux.

**ADR-0004 Package layout.** CLAUDE.md paths are kept, plus the L9 service packages.
- `src/` is a regular package imported as `src.<module>`; `specs/` is a package (`specs.schemas`) holding canonical contracts.
- No wheel: `[tool.uv] package = false`, and pytest uses `pythonpath = ["."]`.
- Rationale: avoids generic top-level names colliding with third-party packages, and keeps the spec as the single source of truth for types.

**ADR-0005 Storage.**
- **Raw market events:** append-only hourly JSONL (`<data>/events/<source>/<symbol>/<YYYY-MM-DD>/<HH>.jsonl`), gzipped on rotation, plus a `.sha256` sidecar.
- **Trader state** (decisions, Jev samples, gates, orders, fills, escalations, mode transitions, metrics): one SQLite journal in WAL mode (`<data>/journal.sqlite3`), single writer task.
- **Recorder health:** `<data>/recorder/status.json`, rewritten atomically every 30 s.
- Dev PC ⇐ Ubuntu sync: `rsync` pull of **closed** `*.jsonl.gz` files only (Phase 4a runbook line).

**ADR-0006 Bars are built from trades, not from venue candles.**
- Deterministic and venue-agnostic; the same code path runs live and in replay.
- Bars are assigned by exchange `event_ts`, half-open `[open, open+Δ)`. A bar closes when a trade with `event_ts ≥ end` arrives, or when `clock ≥ end + 2 s` grace.
- Late trades (for an already-closed bar) are counted in a metric and **never applied**: closed bars are immutable.

**ADR-0007 Cost profiles (L2). Fees are lowest tier, retrieved 2026-12-05.**

| Profile | Venue kind | Entry | Exit (TP / stop) | Fees used | Round trip (fees only) | Source |
|---|---|---|---|---|---|---|
| `uk_spot_limit` | spot | maker (post-only limit) | taker, conservative | 40 bp maker / 80 bp taker | **120 bp** | kraken.com/pro/fees, spot Tier 1 ($0+) |
| `uk_spot_market` | spot | taker | taker | 80 bp taker | **160 bp** | same |
| `perps` | perp | taker | taker | 2 bp maker / 5 bp taker (+ funding) | **10 bp** + funding | kraken.com/pro/fees, futures Tier 1 (UK: Professional Clients only, spec 01 §2.1). Reference: Hyperliquid perps 1.5 / 4.5 bp, funding hourly at 1/8 of the 8 h rate, cap 0.5 %/h. |

Slippage add-on: 1 bp per side [DEFAULT] on every profile. Coinbase and Binance fees: **[UNVERIFIED]**, excluded.

⚠ **Gate finding (unchanged by the lock).** Both UK spot profiles cost more per round trip (120–160 bp) than the spec 01 §2.3 worked-example take-profit (84 bp), so **at entry-tier fees the 5 m/1 h bracket loses money on UK spot by construction.** Phase 4a measures it anyway. Bracket multipliers and horizon are `StrategyConfig` values, so a wider-bracket variant can be benchmarked without new code. The 5 m decision cadence itself is locked (L3) and enforced by a validator.

---

## 3. Runtime View

### 3.1 Services and entry points

| Entry point | Service | Runs on | Reads | Writes |
|---|---|---|---|---|
| `python -m src.recorder` | **Recorder** (feed → event files, status heartbeat) | **Ubuntu now** (systemd, `Restart=always`); PC optionally | public feeds | `<data>/events/`, `<data>/recorder/status.json` |
| `python -m src.trader run` | **Trader** (feed → state → reflex → risk → paper execution) | PC now → Ubuntu systemd (Phase 6) | public feed, Jev, config | `<data>/journal.sqlite3` |
| `python -m src.trader status` / `reset --confirm` | operator tools | anywhere | journal, kill switch | `mode_transitions` |
| `python -m src.backtest replay` / `edge-eval` | replay engine (trader pipeline on `ReplayFeed` + `ReplayClock` + response cache) | anywhere | event files, cache | its own journal; `reports/04a_edge_eval.md` |
| `python -m src.review --date D` | **Brain** (analyzer, Brier, calibration fit, candidates) | scheduled nightly | journal | `candidates/`, `reports/` |

### 3.2 Trader: single asyncio loop, independent tasks

```
             ┌──────── MarketDataFeed (marketdata.HyperliquidPublicFeed | marketdata.ReplayFeed) ────────┐
             │ RawEvent{source, channel, symbol, event_ts, recv_ts, seq, payload}                         │
             └────────────┬────────────────────────────────────────────┬─────────────────────────────────┘
                          ▼                                            ▼
         state: BarBuilder(1m,5m) · BookState · FeatureEngine    RiskTickMonitor (every book/trade, ≥ 1 Hz):
                          │ on 5 m close T                         stops/TP triggers · DD ladder · daily loss ·
                          ▼                                         liquidation buffer · kill switch
   SnapshotBuilder → CausalGuard → serializer (≤ 360 tok) → envelope         │ RiskAction
                          ▼                                                   ▼
               WakeupFilter ── no ──▶ journal                          ModeController ◀── KillSwitch watcher (1 s)
                          │ yes                                         (state machine §8)
                          ▼                                                   │
     JevReflex.decide: 5 concurrent calls, 1.5 s budget → ensemble →           │
     consensus ≥ 0.8? else HOLD (abstain) → ReflexDecision                     │
                          ▼                                                   │
     RiskEngine.authorize: gates G0–G13 + ladder-effective limits ──Rejection──▶ journal (+Escalation)
                          │ Authorization (incl. code-computed stop_px, tp_px)
                          ▼
     OrderManager.execute → entry + stop + TP (stop missing after 2 s → flatten) → PaperExchange
                          │ fills
                          └──────────▶ Portfolio (equity, HWM, day-start equity) ──▶ RiskTickMonitor
   Journal writer task (single SQLite writer) · Metrics flusher (60 s)
```

**Isolation:**
- Awaiting Jev never blocks `RiskTickMonitor`, `KillSwitch` or `ModeController`; each is a separate task.
- Symbols run concurrently; per symbol, at most one decision is in flight.
- Book updates are coalesced (latest wins). Trades and bar closes are never dropped; overflow → `DEGRADED`.

### 3.3 Decision sequence at 5 m close `T` (per symbol)

1. `BarBuilder` emits closed bar `[T−5m, T)`.
2. `FeatureEngine.compute(as_of=T)` → `FeatureSet` with per-feature `event_ts`/`recv_ts`.
3. `SnapshotBuilder.build` → `SnapshotEnvelope`. `CausalGuard` runs inside it, and the envelope validator re-checks causality, alignment, ≤ 504 chars and the hash as a second line of defence.
4. If `journal.has_decision(symbol, T)` (restart mid-bar) → skip.
5. `WakeupFilter.should_wake` → journal `WakeDecision`. No wake → done; **Jev is not called.**
6. `JevReflex.decide(env)` → `ReflexDecision`. It **never raises**: any failure, low consensus, instability or a token-budget breach yields HOLD.
7. `RiskEngine.authorize(...)` → `Authorization` (with Python-computed SL/TP) or `GateResult(passed=False, reason)`.
8. `OrderManager.execute(auth)`: entry, then exchange-side stop and TP. If the stop is not confirmed within 2 s → flatten.
9. Everything is journaled under `decision_id = uuid5(NS, f"{symbol}|{T.isoformat()}")`.

---

## 4. Directory Tree (complete; ★ = created in Phase 2/3, everything else in Phase 4)

```
TradingAgents/
├── CLAUDE.md · AGENTS.md · agenkit.lock.json · .gitignore             (existing)
├── pyproject.toml                           ★ uv project (package = false), pytest config
├── uv.lock                                  ★ generated
├── .env.example                               Phase 4a (flags documented, no values)
├── config/
│   ├── risk_limits.toml                       RiskLimits (L8 ladder)
│   ├── strategy.toml                          StrategyConfig (cadence 300 s, brackets, horizon, cost profile)
│   ├── reflex.toml                            ReflexConfig + MapperThresholds
│   ├── wakeup.toml                            WakeupConfig
│   ├── cost_profiles.toml                     uk_spot_limit · uk_spot_market · perps
│   ├── recorder.toml                          coins, channels, rotation, retention
│   └── calibration/<model_id>/<date>.json     CalibrationArtifact (promoted only via candidates)
├── specs/
│   ├── 01_system_spec.md                      (existing)
│   ├── 02_architecture.md                   ★
│   ├── 03_test_plan.md                      ★
│   ├── __init__.py                          ★
│   ├── schemas.py                           ★ canonical contracts
│   ├── export_json_schema.py                ★
│   ├── reflex_decision.schema.json          ★ generated
│   └── snapshot.schema.json                 ★ generated
├── src/
│   ├── __init__.py
│   ├── common/      __init__.py clock.py ids.py errors.py config.py journal.py metrics.py tls.py
│   ├── marketdata/  __init__.py feed.py hyperliquid_public.py event_store.py replay_feed.py binance_history.py
│   ├── recorder/    __init__.py __main__.py service.py status.py
│   ├── state/       __init__.py types.py bars.py orderbook.py features.py causal.py snapshot.py serializer.py wakeup.py
│   ├── reflex/      __init__.py protocol.py questions.py jev_client.py ensemble.py mapper.py fallback.py cache.py rule_baseline.py
│   ├── risk/        __init__.py limits.py brackets.py kelly.py calibration.py gates.py authorization.py kill_switch.py circuit_breakers.py engine.py
│   ├── execution/   __init__.py protocol.py payload.py costs.py paper.py portfolio.py order_manager.py reconcile.py mode.py
│   ├── trader/      __init__.py __main__.py cli.py main.py preflight.py loop.py
│   ├── backtest/    __init__.py __main__.py replay.py bracket_labeler.py controls.py
│   └── review/      __init__.py __main__.py brier.py edge_eval.py calibrate_fit.py analyzer.py candidates.py
├── tests/                                   ★ (layout in specs/03_test_plan.md)
├── deploy/ubuntu/   ta-recorder.service (Phase 4a) · ta-trader.service · ta-review.service + .timer (Phase 6) · README.md
├── candidates/                                review proposals only
├── reports/                                   04a edge eval, 05 audit
├── data/                                      gitignored: events/, recorder/, journal.sqlite3
└── research/                                  OWNED BY ANOTHER SESSION — never read or staged by this build
```

**Deliberately absent (YAGNI):**
- No live exchange adapter until the UK spot venue is confirmed; the paper trader cannot import one (test-enforced).
- No tax ledger before LIVE.
- No metrics HTTP server, DB server or broker.

---

## 5. Module Contracts (exact public signatures)

Conventions:
- Timestamps are aware UTC `datetime`.
- Paper-engine money and size are `float`, rounded to lot size at the payload boundary.
- `specs.schemas` types are referenced unqualified.

### 5.1 `src/common`

```python
# clock.py
class Clock(Protocol):
    def now(self) -> datetime: ...
class LiveClock: ...                                   # implements Clock
class ReplayClock:                                     # implements Clock
    def __init__(self, start: datetime) -> None: ...
    def advance_to(self, ts: datetime) -> None: ...   # raises ClockRegression if ts < now()

# ids.py
def decision_id_for(symbol: str, as_of_ts: datetime) -> UUID: ...                           # uuid5, deterministic
def client_order_id(decision_id: UUID, leg: Literal["entry", "stop", "tp", "exit"]) -> str: ...  # deterministic

# errors.py — all subclass TAError
TAError · ConfigError · ClockRegression · CausalityViolation · SnapshotInvalid · TokenBudgetExceeded(SnapshotInvalid)
MalformedReflexResponse · LiveGuardError · KillSwitchError · ReconciliationMismatch · OrderRejected · BackpressureOverflow · DataIntegrityError (Phase 4: corrupt/tampered event file — sha256 sidecar mismatch)

# config.py
def project_root() -> Path: ...                                         # dir containing pyproject.toml
def resolve_execution_mode(env: Mapping[str, str]) -> ExecutionMode: ... # missing/unknown → PAPER; exact lowercase
def parse_bool_flag(env: Mapping[str, str], name: str) -> bool: ...     # True only for exact "true"
def load_settings(env: Mapping[str, str], root: Path) -> Settings: ...  # anchors KILL_SWITCH_PATH to root; reads ALLOW_SHORT_PERPS
@dataclass(frozen=True)
class Settings:
    execution_mode: ExecutionMode          # EXECUTION_MODE; default PAPER
    live_trading_confirmed: bool           # LIVE_TRADING_CONFIRMED == "true"
    allow_short_perps: bool                # ALLOW_SHORT_PERPS == "true"
    kill_switch_path: Path                 # KILL_SWITCH_PATH, relative values resolved against root (never CWD); default root/KILL_SWITCH
    data_dir: Path                         # TA_DATA_DIR, resolved against root; default root/data
    strategy: StrategyConfig               # cost_profile from TA_COST_PROFILE (default uk_spot_market); ConfigError if
                                           # allow_short_perps and the profile is not 'perps'
    # secrets (TYPESAFE_API_KEY) are read by trader/main.py only and never stored on Settings (repr-safe)

# journal.py
class Journal:
    def __init__(self, path: Path) -> None: ...
    async def start(self) -> None: ...                                   # creates/migrates schema
    async def append(self, record: JournalRecord) -> None: ...           # upsert; idempotent
    async def has_decision(self, symbol: str, as_of_ts: datetime) -> bool: ...
    async def close(self) -> None: ...

# metrics.py
class Metrics:
    def observe(self, name: str, value: float, **labels: str) -> None: ...
    def incr(self, name: str, by: int = 1, **labels: str) -> None: ...
    async def flush(self, journal: Journal) -> None: ...

# tls.py
def install_system_trust() -> None: ...                                  # truststore.inject_into_ssl()
async def tls_self_test(urls: Sequence[str], timeout_s: float = 5.0) -> dict[str, bool]: ...
```

### 5.2 `src/marketdata` (shared by recorder and trader; no numpy, no Jev)

```python
# feed.py
class MarketDataFeed(Protocol):
    def stream(self) -> AsyncIterator[RawEvent]: ...
# hyperliquid_public.py
class HyperliquidPublicFeed:                           # implements MarketDataFeed
    def __init__(self, coins: Sequence[str], *, ws_url: str, info_url: str, clock: Clock,
                 ctx_poll_s: float = 15.0, stale_after_s: float = 5.0) -> None: ...
# event_store.py
class EventWriter:
    def __init__(self, root: Path, clock: Clock) -> None: ...
    def write(self, ev: RawEvent) -> None: ...         # hourly file per (source, symbol); rotation → gzip + .sha256
    def write_gap(self, source: str, symbol: str, channel: str, start: datetime, end: datetime) -> None: ...
    def close(self) -> None: ...
def read_events(files: Sequence[Path]) -> Iterator[RawEvent]: ...   # verifies sha256 sidecar when present
# replay_feed.py
class ReplayFeed:                                      # implements MarketDataFeed
    def __init__(self, files: Sequence[Path], clock: ReplayClock) -> None: ...  # yields in recv_ts order; advances clock
# binance_history.py
def download_daily(market: Literal["spot", "um"], dataset: Literal["klines", "aggTrades"], symbol: str,
                   day: date, dest: Path, *, interval: str | None = None) -> Path: ...   # verifies .CHECKSUM
```

### 5.3 `src/recorder` (L9)

```python
# service.py
class RecorderService:
    def __init__(self, feed: MarketDataFeed, writer: EventWriter, status: StatusReporter, clock: Clock, *,
                 backoff_s: Sequence[float] = (1.0, 2.0, 5.0, 10.0, 30.0)) -> None: ...
    async def run(self, stop: asyncio.Event) -> None: ...   # never trades; reconnects forever; records gaps
#   stream() ending or raising ConnectionError/OSError → status.on_reconnect, writer.write_gap(last_event_ts → now),
#   sleep next backoff (last value repeats), re-subscribe. Any other exception propagates (systemd restarts).
# status.py
class StatusReporter:
    def __init__(self, path: Path, clock: Clock, every_s: float = 30.0) -> None: ...
    def on_event(self, ev: RawEvent) -> None: ...
    def on_reconnect(self, channel: str) -> None: ...
    def snapshot(self) -> RecorderStatus: ...
    async def run(self, stop: asyncio.Event) -> None: ...  # atomic write of status.json
# __main__.py: python -m src.recorder [--config config/recorder.toml] [--data DIR]
```

### 5.4 `src/state`

```python
# types.py — frozen dataclasses
Trade(symbol, event_ts, recv_ts, price: float, size: float, side: Literal["buy","sell"], trade_id: str)
BookLevel(price: float, size: float)
BookSnapshot(symbol, event_ts, recv_ts, bids: tuple[BookLevel, ...], asks: tuple[BookLevel, ...])   # bids desc, asks asc
AssetCtx(symbol, event_ts, recv_ts, funding_1h: float, open_interest: float, mark_px: float, oracle_px: float)
Bar(symbol, interval_s: int, open_ts, close_ts, open, high, low, close, volume, taker_buy_volume, trade_count: int,
    big_prints: int, last_event_ts, last_recv_ts)
FeatureValue(name: str, value: float | int | str, event_ts: datetime, recv_ts: datetime)
FeatureSet(symbol: str, as_of_ts: datetime, values: Mapping[str, FeatureValue])
PositionView(side: Literal["flat","long","short"], upnl_r: float, bars_held: int)

# bars.py
class BarBuilder:
    def __init__(self, symbol: str, interval_s: int, *, close_grace_s: float = 2.0) -> None: ...
    def on_trade(self, trade: Trade) -> list[Bar]: ...          # bars closed by this trade
    def on_clock(self, now: datetime) -> list[Bar]: ...         # closes bars past end + grace
    @property
    def late_trades(self) -> int: ...

# orderbook.py
class BookState:
    def apply(self, snap: BookSnapshot) -> None: ...            # ignores out-of-order (event_ts < last)
    def latest(self) -> BookSnapshot | None: ...
    def as_of(self, ts: datetime) -> BookSnapshot | None: ...   # latest with event_ts ≤ ts
    def obi_time_weighted(self, levels: int, start: datetime, end: datetime) -> float: ...
    def median_spread_bp(self, start: datetime, end: datetime) -> float: ...

# features.py — pure math + engine
def log_return_bp(p0: float, p1: float) -> float: ...                  # ln(p1/p0)·1e4
def ema(values: Sequence[float], n: int) -> float: ...                 # α = 2/(n+1), seeded with SMA of first n
def realized_vol_ann_pct(log_returns_1m: Sequence[float]) -> float: ... # stdev(ddof=1)·√525600·100
def atr_bp(bars: Sequence[Bar], n: int = 14) -> float: ...             # SMA of true range over last n / last close ·1e4
def order_book_imbalance(bids: Sequence[BookLevel], asks: Sequence[BookLevel], levels: int = 5) -> float: ...
def zscore(x: float, window: Sequence[float]) -> float: ...            # window excludes x; ddof=1; 0.0 if stdev == 0
def percentile_rank(x: float, window: Sequence[float]) -> float: ...   # fraction of window ≤ x
@dataclass(frozen=True)
class FeatureConfig:                                # all defaults per spec 01 §4.1; FeatureConfig() is valid
    obi_levels: int = 5; obi_window_s: int = 60; spread_window_s: int = 60; vwap_bars: int = 288
    z_window_bars: int = 288; depth_median_days: int = 7; range_pctl_days: int = 30
class FeatureEngine:
    def __init__(self, symbol: str, cfg: FeatureConfig) -> None: ...
    def on_bar(self, bar: Bar) -> None: ...
    def on_book(self, snap: BookSnapshot) -> None: ...
    def on_ctx(self, ctx: AssetCtx) -> None: ...
    def compute(self, as_of: datetime, position: PositionView) -> FeatureSet: ...  # uses only data with event_ts ≤ as_of; SnapshotInvalid if warm-up incomplete

# causal.py
class CausalGuard:
    def __init__(self, max_age: Mapping[str, timedelta]) -> None: ...  # groups: book 5 s, trades 5 s, ctx 120 s
    def check(self, fs: FeatureSet, *, built_ts: datetime) -> None: ... # CausalityViolation | SnapshotInvalid(stale)

# serializer.py
# constants re-exported from specs.schemas: MAX_STATE_TOKENS = 360, CONSERVATIVE_CHARS_PER_TOKEN = 1.40, MAX_STATE_CHARS = 504
def serialize(snap: ModelSnapshot) -> str: ...                         # compact JSON, schema key order; raises TokenBudgetExceeded
def estimate_tokens(serialized: str) -> int: ...                       # ceil(len / 1.40)
def snapshot_id(serialized: str) -> str: ...                           # sha256 hex

# snapshot.py
class SnapshotBuilder:
    def __init__(self, guard: CausalGuard, clock: Clock) -> None: ...
    def build(self, fs: FeatureSet, *, data_gaps: int) -> SnapshotEnvelope: ...

# wakeup.py
class WakeupFilter:
    def __init__(self, cfg: WakeupConfig) -> None: ...
    def should_wake(self, env: SnapshotEnvelope, ctx: WakeContext) -> WakeDecision: ...
@dataclass(frozen=True)
class WakeContext:
    mode: Mode; in_position: bool; cooldown_active: bool
    minutes_since_last_call: float | None          # None = never called → heartbeat fires
    last_rv_ratio: float | None                    # rv_ratio at the previous call (crossing detection)
    r5m_sigma_bp: float                            # σ of 5 m returns over the trailing 288 closed bars
@dataclass(frozen=True)
class WakeDecision:
    wake: bool; triggers: tuple[str, ...]          # e.g. ("return_shock", "in_position")
```

### 5.5 `src/reflex`

```python
# protocol.py
class ReflexClient(Protocol):
    async def decide(self, env: SnapshotEnvelope) -> ReflexDecision: ...   # MUST NOT raise

# questions.py
QUESTION_SET_VERSION: Final = "qset/1"
def build_questions() -> dict[str, Choice | Score | Noul]: ...  # keys: regime, direction, toxic_flow, setup_quality, risk_state

# ensemble.py
@dataclass(frozen=True)
class JevSample:
    regime: Mapping[Regime, float]; direction: Mapping[Direction, float]; direction_conf_vendor: float
    toxic_noul: float; setup: tuple[float, float, float, float]; risk: Mapping[RiskState, float]
    input_tokens: int; latency_ms: int
def parse_sample(resp: SystemOneResponse, latency_ms: int) -> JevSample: ...  # MalformedReflexResponse on any violation
def pairwise_argmax_disagreement(argmaxes: Sequence[str]) -> float: ...       # #{i<j: a_i≠a_j}/C(K,2); 0.0 if K < 2
def modal_consensus(argmaxes: Sequence[str]) -> float: ...                    # share of samples equal to the modal argmax
def aggregate(samples: Sequence[JevSample], *, requested: int) -> EnsembleStats: ...
#   means are element-wise over OK samples; direction argmax uses direction_argmax (tie → FLAT)
#   direction_pmax_std = POPULATION std over samples of P(d*), d* = argmax of the MEAN direction probs
#   toxic_noul_std likewise; < 3 samples → MalformedReflexResponse
#   all threshold comparisons in mapper use a 1e-9 absolute tolerance on the inclusive side (≥ th − 1e-9)

# mapper.py
def map_to_decision(stats: EnsembleStats, env: SnapshotEnvelope, *, decision_id: UUID, decision_ts: datetime,
                    model_id: str, th: MapperThresholds) -> ReflexDecision: ...
#   abstain → direction=FLAT with abstain_reason ∈ {"low_consensus", "unstable"} when
#   modal_consensus < th.min_direction_consensus  or  direction_pmax_std > th.max_direction_pmax_std

# fallback.py
def fallback_decision(env: SnapshotEnvelope, *, decision_id: UUID, decision_ts: datetime,
                      reason: FallbackReason) -> ReflexDecision: ...

# jev_client.py
class JevReflex:                                     # implements ReflexClient
    def __init__(self, client: AsyncTypeSafeClient, cfg: ReflexConfig, th: MapperThresholds,
                 cache: ResponseCache, clock: Clock, metrics: Metrics) -> None: ...
    async def calibrate_baseline(self) -> int: ...  # question-only token baseline per (model_id, qset)
    async def decide(self, env: SnapshotEnvelope) -> ReflexDecision: ...
#   5 concurrent system_one(state=env.model_snapshot (json), questions=..., model=cfg.model_id,
#   retry=RetryPolicy(max_retries=0, timeout=cfg.per_call_timeout_s)) inside asyncio.timeout(cfg.budget_s);
#   < cfg.min_ok parsed → fallback(INSUFFICIENT_SAMPLES); measured state_tokens > 360 → fallback(TOKEN_BUDGET)

# cache.py
class ResponseCache:
    async def get(self, key: SampleKey) -> JevSample | None: ...
    async def put(self, key: SampleKey, sample: JevSample, raw_json: str) -> None: ...
# SampleKey = (snapshot_id, question_set_version, model_id, sample_idx)

# rule_baseline.py
class RuleBaselineReflex:                            # implements ReflexClient; deterministic control arm
    def __init__(self, cfg: RuleBaselineConfig, clock: Clock) -> None: ...
```

### 5.6 `src/risk`

```python
# limits.py
def load_risk_limits(path: Path) -> RiskLimits: ...
def effective_limits(base: RiskLimits, tier: DrawdownTier) -> EffectiveLimits: ...
#   NONE      → kelly 0.25, risk/trade 0.5 %, symbol cap 1.0×, gross cap 1.5×, entries allowed
#   STEP_DOWN → kelly 0.125, risk/trade 0.25 %, symbol cap 0.5×, gross cap 0.75×, entries allowed   (L8 5 %)
#   REDUCE_ONLY / HALT → entries NOT allowed                                                      (L8 10 % / 15 %)

# brackets.py — the ONLY source of SL/TP prices (L7)
def compute_bracket(side: Direction, entry_px: float, atr_bp: float, cfg: StrategyConfig) -> Bracket: ...
#   stop_frac = clip(cfg.stop_atr_mult·atr_bp, cfg.stop_min_bp, cfg.stop_max_bp)/1e4 ; tp_frac = cfg.tp_stop_ratio·stop_frac
#   LONG: stop = entry·(1−stop_frac), tp = entry·(1+tp_frac) ; SHORT mirrored ; FLAT → ValueError

# kelly.py — pure
def payoff_ratio(stop_frac: float, tp_frac: float, cost_frac: float) -> float: ...   # (t−c)/(s+c)
def breakeven_p(b: float) -> float: ...                                               # 1/(1+b)
def kelly_fraction(p: float, b: float) -> float: ...                                  # p − (1−p)/b
@dataclass(frozen=True)
class EffectiveLimits:
    kelly_multiplier: float; max_risk_per_trade: float; max_symbol_notional_frac: float
    max_gross_notional_frac: float; entries_allowed: bool
@dataclass(frozen=True)
class SizingResult:
    risk_frac: float; notional: float; qty: float; reject: ReasonCode | None   # reject ∈ {G11_NO_EDGE, G11_NOT_CALIBRATED, G12_SIZE_BELOW_MIN}
def size_position(*, p_cal: float | None, b: float, stop_frac: float, cost_frac: float, equity: float,
                  price: float, lot_size: float, min_notional: float, gross_used: float,
                  eff: EffectiveLimits, edge_buffer: float, cold_start_paper_risk: float | None) -> SizingResult: ...
#   p_cal None and cold_start_paper_risk set → risk_frac = cold_start_paper_risk (paper only); None and unset → G11_NOT_CALIBRATED
#   p_cal < breakeven_p(b) + edge_buffer or kelly ≤ 0 → G11_NO_EDGE
#   risk_frac = min(eff.kelly_multiplier · kelly, eff.max_risk_per_trade); notional = risk_frac·equity/(stop_frac + cost_frac)
#   notional ≤ eff.max_symbol_notional_frac·equity and ≤ eff.max_gross_notional_frac·equity − gross_used; qty floored to lot_size

# calibration.py
class Calibrator:
    @classmethod
    def load(cls, path: Path | None) -> "Calibrator": ...      # None → cold start
    def p_cal(self, p_dir: float, regime: Regime) -> float | None: ...
    def is_ready(self, min_n: int) -> bool: ...

# gates.py — pure, ordered G0..G13; first failure wins
@dataclass(frozen=True)
class GateContext:
    decision: ReflexDecision; envelope_valid: bool; mode: Mode; kill_switch_tripped: bool
    strategy: StrategyConfig; limits: RiskLimits; dd_tier: DrawdownTier; daily_halted: bool
    code_risk_state: RiskState; position_open: bool; cooldown_active: bool; entries_today: int
    sizing: SizingResult; spread_bp: float; depth_l5_notional: float; liquidation_buffer_ok: bool
def evaluate_gates(ctx: GateContext) -> GateResult: ...
#   G0: kill switch → G0_KILL_SWITCH; mode REDUCE_ONLY → G0_REDUCE_ONLY; mode ∉ {PAPER_RUNNING, LIVE_RUNNING} → G0_MODE
#   G4: SHORT and not strategy.shorts_allowed → G4_SHORT_NOT_ALLOWED (= hold; L1)
#   G10: daily_halted → G10_DAILY_LOSS; dd_tier ∈ {REDUCE_ONLY, HALT} → G10_DRAWDOWN (STEP_DOWN passes with reduced limits)

# authorization.py — non-forgeable; carries the Python-computed bracket
class Authorization:
    decision_id: UUID; symbol: str; side: Direction; qty: float; notional: float; entry_ref_px: float
    stop_px: float; tp_px: float; time_stop_ts: datetime; risk_frac: float; issued_ts: datetime
#   direct construction raises TypeError; validates stop/tp on the correct sides of entry_ref_px
def _issue(**fields: object) -> Authorization: ...             # imported only by risk/engine.py (test-enforced)

# kill_switch.py
class KillSwitch:
    def __init__(self, path: Path) -> None: ...                # absolute; ConfigError otherwise
    def check_armed(self) -> None: ...                         # KillSwitchError if parent missing / not writable
    def is_tripped(self) -> bool: ...
    def trip(self, reason: str) -> None: ...                   # atomic, idempotent; writes reason + ts
    async def watch(self, on_trip: Callable[[], Awaitable[None]], interval_s: float = 1.0) -> None: ...

# circuit_breakers.py — implements the L8 ladder (DrawdownTier is in specs.schemas)
# Boundaries are INCLUSIVE with a relative epsilon: tier reached iff (hwm − equity) ≥ threshold·hwm·(1 − 1e-9)
@dataclass(frozen=True)
class FlattenAll:  reason: str
@dataclass(frozen=True)
class EnterMode:   mode: Mode; reason: str
@dataclass(frozen=True)
class TripKillSwitch: reason: str
@dataclass(frozen=True)
class Escalate:    kind: str; severity: Severity
RiskAction = FlattenAll | EnterMode | TripKillSwitch | Escalate
def ladder_actions(prev: DrawdownTier, new: DrawdownTier, daily_breached_now: bool) -> list[RiskAction]: ...
#   new tier reached (prev < new):  STEP_DOWN → [Escalate("drawdown_step_down", WARN)]
#                                   REDUCE_ONLY → [EnterMode(REDUCE_ONLY), Escalate("brain_review_drawdown", CRITICAL)]
#                                   HALT → [FlattenAll, TripKillSwitch, EnterMode(HALTED), Escalate("drawdown_halt", CRITICAL)]
#   daily_breached_now → [FlattenAll, EnterMode(PAUSED_DAILY), Escalate("daily_loss_halt", CRITICAL)] (appended after tier actions)
class DrawdownMonitor:
    def __init__(self, limits: RiskLimits, starting_equity: float) -> None: ...
    def update(self, equity: float) -> DrawdownTier: ...       # dd = 1 − equity/HWM; ≥5 % STEP_DOWN, ≥10 % REDUCE_ONLY, ≥15 % HALT
    #   tiers only escalate automatically; STEP_DOWN clears when dd < limits.step_down_clear_below (3 %);
    #   REDUCE_ONLY clears only via acknowledge_reduce_only() AND dd < 10 %; HALT never clears
    def acknowledge_reduce_only(self) -> bool: ...
    @property
    def hwm(self) -> float: ...
class DailyLossMonitor:
    def __init__(self, limits: RiskLimits) -> None: ...
    def update(self, equity: float, now: datetime) -> bool: ...  # True ⇔ (day_start − equity)/day_start ≥ 3 %; resets at 00:00 UTC
    def halted_until(self) -> datetime | None: ...               # next 00:00 UTC while halted
class CooldownTracker:
    def on_trade_closed(self, symbol: str, pnl: float, closed_ts: datetime) -> None: ...
    def blocked(self, symbol: str, now: datetime) -> bool: ...
def code_risk_state(tier: DrawdownTier, daily_loss_frac: float, degraded: bool) -> RiskState: ...
#   Phase 4: no loss-streak term (it deadlocked entries); streaks → CooldownTracker pause (N losses → pause, streak reset)

# engine.py
class RiskEngine:
    def __init__(self, limits: RiskLimits, strategy: StrategyConfig, settings: Settings, calibrator: Calibrator,
                 kill_switch: KillSwitch, costs: CostModel, dd: DrawdownMonitor, daily: DailyLossMonitor,
                 cooldowns: CooldownTracker, clock: Clock) -> None: ...
    def authorize(self, decision: ReflexDecision, env: SnapshotEnvelope, portfolio: PortfolioView,
                  book: BookSnapshot, mode: Mode) -> Authorization | GateResult: ...
    def on_tick(self, portfolio: PortfolioView, now: datetime) -> list[RiskAction]: ...   # = monitors.update + ladder_actions
```

### 5.7 `src/execution`

```python
# protocol.py
class ExchangeAdapter(Protocol):
    async def submit(self, order: OrderPayload) -> OrderAck: ...      # idempotent on client_order_id
    async def order_status(self, client_order_id: str) -> OrderStatus: ...
    async def cancel(self, client_order_id: str) -> None: ...
    async def cancel_all(self, symbol: str | None = None) -> None: ...
    async def positions(self) -> list[PositionRecord]: ...
    async def equity(self) -> float: ...
    def fills(self) -> AsyncIterator[FillRecord]: ...

# payload.py
class OrderPayload:                       # frozen; constructible only via these classmethods
    @classmethod
    def entry(cls, auth: Authorization) -> "OrderPayload": ...
    @classmethod
    def protective(cls, auth: Authorization, leg: Literal["stop", "tp"]) -> "OrderPayload": ...  # reduce-only
    @classmethod
    def reduce_only_exit(cls, position: PositionRecord, reason: str) -> "OrderPayload": ...

# costs.py
class CostModel:
    def __init__(self, profile: CostScenario) -> None: ...
    def fee(self, notional: float, liquidity: Literal["maker", "taker"]) -> float: ...
    def round_trip_cost_frac(self, *, funding_8h_bp: float, horizon_s: int) -> float: ...   # entry per profile + taker exit + 2×slippage + funding (perp)

# paper.py
class PaperExchange:                      # implements ExchangeAdapter; reference implementation
    def __init__(self, costs: CostModel, clock: Clock, *, latency_ms: int = 250, slippage_bp: float = 1.0,
                 shorts_allowed: bool, starting_equity: float) -> None: ...
    def on_book(self, snap: BookSnapshot) -> None: ...   # taker fills walk this book (after latency); stop/TP triggers
    def on_trade(self, t: Trade) -> None: ...            # maker fills only when a trade prints THROUGH the price

# portfolio.py
class Portfolio:
    def apply_fill(self, fill: FillRecord) -> None: ...
    def mark(self, marks: Mapping[str, float], now: datetime) -> None: ...
    def view(self) -> PortfolioView: ...                 # equity, hwm, day_start_equity, positions, gross_notional

# order_manager.py
class OrderManager:
    def __init__(self, adapter: ExchangeAdapter, journal: Journal, clock: Clock, *,
                 live_guard: Callable[[], LiveGuardResult] | None, stop_deadline_s: float = 2.0,
                 submit_timeout_s: float = 2.0) -> None: ...
    async def execute(self, auth: Authorization) -> ExecutionReport: ...  # entry → stop + tp; stop missing at deadline → flatten
    async def flatten_all(self, reason: str) -> None: ...

# reconcile.py
def reconcile(local: PortfolioView, remote_positions: Sequence[PositionRecord],
              remote_open_orders: Sequence[OpenOrder]) -> ReconcileResult: ...   # also: every position has a live stop

# mode.py
ALLOWED_TRANSITIONS: Final[Mapping[Mode, frozenset[Mode]]]
class ModeController:
    def __init__(self, execution_mode: ExecutionMode, journal: Journal, clock: Clock) -> None: ...
    @property
    def mode(self) -> Mode: ...
    @property
    def entries_allowed(self) -> bool: ...    # only PAPER_RUNNING / LIVE_RUNNING
    def transition(self, to: Mode, reason: str) -> None: ...   # illegal → ValueError; HALTED/REFUSED absorbing
def live_guard(settings: Settings, kill_switch: KillSwitch, calibrator: Calibrator,
               reconciled: bool, tls_ok: bool) -> LiveGuardResult: ...
```

### 5.8 `src/trader`, `src/backtest`, `src/review`

```python
# trader/main.py — composition root (the only place adapters are wired)
async def run_trader(settings: Settings, stop: asyncio.Event) -> int: ...
# trader/preflight.py
async def run_preflight(settings: Settings) -> PreflightReport: ...   # TLS, clock skew, config invariants, kill switch armed,
                                                                      # data dir (OneDrive warning), Jev auth + token baseline
# trader/loop.py
class DecisionLoop:
    async def on_bar_close(self, symbol: str, as_of: datetime) -> None: ...

# backtest/replay.py
async def run_replay(files: Sequence[Path], reflex: ReflexClient, *, profile: CostScenario, strategy: StrategyConfig,
                     limits: RiskLimits, journal_path: Path) -> ReplayResult: ...
# backtest/bracket_labeler.py — offline only; the only module permitted to read past as_of_ts
def label_bracket(*, side: Direction, entry_px: float, stop_frac: float, tp_frac: float, horizon_bars: int,
                  future_bars: Sequence[Bar], cost_frac: float) -> BracketOutcome: ...   # same-bar stop & TP → LOSS
# backtest/controls.py
class RandomReflex:                       # implements ReflexClient
    def __init__(self, seed: int, clock: Clock) -> None: ...

# review/brier.py
def brier_score(p: Sequence[float], y: Sequence[int]) -> float: ...
def brier_by(p: Sequence[float], y: Sequence[int], groups: Sequence[str]) -> dict[str, float]: ...
def reliability_bins(p: Sequence[float], y: Sequence[int], n_bins: int = 10) -> list[ReliabilityBin]: ...
# review/calibrate_fit.py — pure-Python PAV
def fit_isotonic(x: Sequence[float], y: Sequence[int]) -> IsotonicMap: ...
def shrink(p_hat: float, n: int, *, prior: float = 0.45, m: int = 50) -> float: ...
# review/edge_eval.py
def evaluate_arms(results: Mapping[str, ReplayResult], *, profiles: Sequence[CostScenario],
                  n_boot: int = 2000, seed: int = 0) -> EdgeReport: ...   # arms: jev, rule_baseline, random × 3 profiles
# review/analyzer.py
def analyze_day(journal_path: Path, day: date) -> SessionReport: ...       # incl. ensemble disagreement + abstention stats
# review/candidates.py
def write_candidate(name: str, content: str, *, candidates_dir: Path) -> Path: ...   # refuses paths outside candidates_dir
```

---

### 5.9 Phase 4 contract additions (Gate 4)

- `RawEvent.channel` adds `"bbo"`. Measured on 2026-12-05: Hyperliquid `l2Book` arrives about every 10 s and `bbo` about 3/s. Top of book, spread, stop triggers and paper touch prices use `bbo` (staleness group `book`, 5 s). OBI and depth use `l2Book` (new group `depth`, 15 s). Feature names are `"<group>:<block>.<field>"`.
- `ReflexDecision.source` adds `"random_control"` (seeded control arm). `GateContext.allowed_sources` (default `{"jev"}`) lets offline replays admit control arms. `RiskEngine` raises `ConfigError` if LIVE is configured with anything but `{"jev"}`.
- `FeatureConfig.min_warmup_bars = 49` (r_4h computable) and `min_1m_bars = 31`. Longer windows use the history available, capped at their nominal length.
- `code_risk_state` drops the loss-streak term, which deadlocked entries. Streaks use `CooldownTracker`'s time-boxed pause, which resets the streak.
- The journal adds `outcomes(decision_id, symbol, as_of_ts, side, p_dir, regime, label, r_multiple, origin)`. These are shadow bracket labels for every directional decision, resolved only from bars that have already closed, and they feed `review/nightly_postmortem.py`.
- The Reflex adapters behind `ReflexClient` are:
  - `JevReflex` (production);
  - `DeterministicMockClient` (a network-free `system_one` transport that runs the full Jev path);
  - `cached_replay_reflex` (answers only from the response cache);
  - `RuleBaselineReflex`;
  - `RandomReflex`.
- The vendor-confidence consistency tolerance is 0.02, not spec 01's 1e-3, because Jev rounds probabilities to 2 dp.

## 6. Data Model

### 6.1 Contracts in `specs/schemas.py`

| Model | Purpose | Writer → readers |
|---|---|---|
| `ModelSnapshot` (`snap/1`; `SnapPx/Vol/Flow/Deriv/Pos`) | exactly what Jev sees; per-field precision enforced | state → reflex |
| `SnapshotEnvelope` (`envelope/1`) | snapshot + causal metadata. Validator: every `feature_event_ts ≤ as_of_ts`, every `feature_recv_ts ≤ built_ts`, `built_ts ≥ as_of_ts`, 5 m alignment, `len(serialized) ≤ 504`, `sha256(serialized) == snapshot_id` | state → reflex, risk, journal |
| `ReflexRaw` | ensemble means, **`direction_disagreement`, `direction_consensus`, `regime_disagreement`, `direction_pmax_std`, `toxic_noul_std`, `abstain_reason`**, `state_tokens_measured` | reflex → journal, review |
| `ReflexDecision` (`reflex/1`) | the six judged fields. Validator: causality, canonical fallback, pinned model, `confidence == f(direction_probs)`, abstention ⇒ `FLAT`, otherwise `direction == argmax` (tie → `FLAT`) | reflex → risk, journal |
| `GateResult` + `ReasonCode` | G0–G13 outcome | risk → journal, review |
| `EscalationEvent` | dedupe-keyed escalation (incl. `brain_review_drawdown`) | risk, mode → journal |
| `FillRecord`, `PositionRecord` | execution facts | execution → portfolio, journal |
| `ModeTransition` | state-machine audit | mode → journal |
| `RawEvent` | recorded market event | marketdata → recorder, state |
| `RecorderStatus` | recorder heartbeat | recorder → ops |
| Config: `RiskLimits`, `StrategyConfig`, `ReflexConfig`, `MapperThresholds`, `WakeupConfig`, `CostScenario` | **MUST invariants are validators**: L3 cadence = 300 s; L4 K = 5, consensus ≥ 0.8; L6 ≤ 360 tokens; L8 ladder values and ordering; Kelly ≤ 0.25, step-down Kelly ≤ 0.125; daily ≤ 3 %; halt ≤ 15 % | config → all |
| `CalibrationArtifact` | isotonic map + metadata (model_id, qset, n, fit window) | review → risk |

### 6.2 Journal (SQLite WAL `<data>/journal.sqlite3`; `schema_version` table; forward-only migrations)

| Table | Primary key | Columns |
|---|---|---|
| `envelopes` | `snapshot_id` | `symbol, as_of_ts, json` |
| `wake_decisions` | `(symbol, as_of_ts)` | `wake, triggers_json` |
| `jev_samples` | `(snapshot_id, qset, model_id, sample_idx)` | `raw_json, latency_ms, input_tokens, ts` |
| `decisions` | `decision_id`, `UNIQUE(symbol, as_of_ts)` | `source, direction, confidence, direction_disagreement, direction_consensus, abstain_reason, json` |
| `gate_results` | `decision_id` | `passed, reason_code, json` |
| `escalations` | `(dedupe_key, hour_bucket)` | `kind, severity, count, first_ts, last_ts, json` |
| `orders` | `client_order_id` | `decision_id, leg, status, json` |
| `fills` | `fill_id` | `client_order_id, symbol, ts, json` |
| `ladder_events` | `id` | `ts, tier_from, tier_to, equity, hwm, day_start_equity` |
| `mode_transitions` | `id` | `ts, from_mode, to_mode, reason` |
| `metrics` | `(name, labels, ts_bucket)` | `count, sum, min, max, last` |

All writes are upserts, so restarts and replays are idempotent. Replay writes its own journal file.

---

## 7. Failure Strategy

### 7.1 Per boundary

| Boundary | Timeout | Retries | On failure | Idempotency / reconciliation |
|---|---|---|---|---|
| WS feed (trader and recorder) | channel stale after 5 s | reconnect, expo 0.5 → 30 s with jitter, unbounded | trader: `DEGRADED` while stale. Recorder: gap marker + status. | dedupe by `seq`/trade_id; book reset on reconnect |
| Info REST | 2 s | 2 (off hot path) | ctx stale > 120 s → snapshot INVALID → no wake | — |
| Jev ensemble | 1.2 s/call, **1.5 s total** | **0** | < 3 parsed → HOLD; malformed → HOLD; consensus < 0.8 or pmax_std > 0.08 → **abstain HOLD**; state_tokens > 360 → HOLD + warn; 401/403 → HOLD + critical; 429/529 → HOLD + metric | cache by `SampleKey` |
| Risk layer | — | — | **any exception → HALTED** (fail closed) | pure; no side effects before `Authorization` |
| Order submit | 2 s | on timeout: `order_status(cid)` first, then resubmit **the same** cid (max 2) | still unknown → flatten symbol + `DEGRADED` | deterministic cid; adapter dedupes |
| Protective stop / TP (L7) | stop confirmed ≤ 2 s after entry fill | 1 resubmit | stop missing → **flatten immediately** + warn | reconcile asserts every position has a stop |
| Reconciliation | 60 s + at startup | — | mismatch → **HALTED** | — |
| Journal write | 3 s flush | queued | writer failure → `DEGRADED` (no entries without audit) | upserts |
| Kill switch | watcher 1 s | — | tripped → HALTED ≤ 1 s; not armed at preflight → REFUSED (live) / warn (paper) | atomic `trip()` |
| Clock | skew check every 10 min | — | > 500 ms → `DEGRADED` | — |
| Daily loss (L8) | checked every tick | — | ≥ 3 % → flatten + `PAUSED_DAILY` → resume at next 00:00 UTC with new day-start equity | `ladder_events` |
| Drawdown ladder (L8) | checked every tick | — | 5 % step-down · 10 % `REDUCE_ONLY` + Brain escalation · 15 % flatten + trip kill switch + `HALTED` | `ladder_events` |
| Process restart | — | — | resume from the journal's single-row `trader_state` (saved after every fill, ladder change and bar close; HWM-only changes at most every 5 s): paper account + resting stop/TP, HWM + tier, day-start + daily pause, cooldowns, entries/day, open trades, sticky DEGRADED. Restored REDUCE_ONLY / PAUSED_DAILY are re-entered. **Refuse (exit 2)** on unreadable/unknown state, a recorded HALT, a portfolio/exchange mismatch or a position in an unconfigured symbol, until `python -m src.main --reset-state --confirm` (archives to `trader_state_archive`). A restored position without a stop → DEGRADED `unprotected`. `has_decision` prevents double decisions; paper fill ids continue from the journal's highest id | uuid5 `decision_id`; fill ids never reused |
| Recorder disk | — | — | free space < 2 GB → status `degraded` + log; retention prunes oldest gz beyond `retention_days` | — |

### 7.2 First-class metrics

| Metric | Definition | Alert / use |
|---|---|---|
| **`reflex.ensemble.direction_disagreement`** | per decision: `#{i<j: a_i≠a_j} / C(K,2)` (K = 5 → 10 pairs) | stored on `ReflexRaw` and the `decisions` row. Hourly/daily mean and p90. Warn if the daily mean > 0.25 [DEFAULT]. Review stratifies Brier and edge by bucket {0, (0, 0.3], > 0.3}. |
| **`reflex.ensemble.direction_consensus`** | modal argmax share (1.0, 0.8, 0.6, 0.4) | abstain if < 0.8 (L4) |
| **`reflex.abstain{reason}`** | count of `low_consensus` / `unstable` | abstention rate per day (review) |
| `reflex.ensemble.regime_disagreement`, `direction_pmax_std`, `toxic_noul_std` | as named | monitoring / instability veto |
| `reflex.state_tokens` | measured state tokens per call | > 360 → HOLD (L6); p95 trend |
| `reflex.samples_ok`, `reflex.fallback{reason}`, `reflex.latency_ms` | — | ≥ 3 consecutive fallbacks → DEGRADED; p95 > 1000 ms warn |
| `wakeup.rate{trigger}` | woken / bars | over-trigger check |
| `gates.reject{reason_code}` | — | gate pass-rate analysis |
| `risk.ladder_tier`, `risk.daily_loss_frac`, `portfolio.equity`, `portfolio.hwm` | — | L8 |
| `bars.late_trades`, `feed.stale_s{channel}`, `feed.reconnects` | — | data quality |
| `recorder.events{channel}`, `recorder.gaps`, `recorder.disk_free_gb` | in `status.json` | ops |

---

## 8. State Machine (spec 01 §6, updated by L8)

`Mode ∈ {BOOT, PREFLIGHT, PAPER_RUNNING, LIVE_RUNNING, DEGRADED, PAUSED_DAILY, REDUCE_ONLY, HALTED, REFUSED}`. `ExecutionMode ∈ {paper, live}` is fixed per process.

| From | Allowed to |
|---|---|
| BOOT | PREFLIGHT |
| PREFLIGHT | PAPER_RUNNING (paper) · LIVE_RUNNING (live, guard ok) · REFUSED · HALTED |
| PAPER_RUNNING / LIVE_RUNNING | DEGRADED · PAUSED_DAILY · REDUCE_ONLY · HALTED |
| DEGRADED | its running mode · PAUSED_DAILY · REDUCE_ONLY · HALTED |
| PAUSED_DAILY | its running mode (at next 00:00 UTC) · REDUCE_ONLY · HALTED |
| REDUCE_ONLY | its running mode (operator ack **and** DD < 10 %) · PAUSED_DAILY · HALTED |
| HALTED, REFUSED | ∅ (terminal; restart after `reset --confirm` with the kill-switch file removed) |

- `entries_allowed` is true only in PAPER_RUNNING / LIVE_RUNNING, and also requires drawdown tier ≤ STEP_DOWN.
- In REDUCE_ONLY, protective orders and reduce-only exits still run.
- DEGRADED is reason-tracked (Phase 5 audit): `reflex` (≥ 3 consecutive fallbacks), `clock` (|skew| > 500 ms or
  unmeasurable; re-checked every 10 min while healthy and every 60 s while degraded, and cleared without a restart
  once the clock is fixed), `preflight` (any other non-critical preflight warning), `unprotected` (an entry left without stop + TP whose flatten also failed). The mode returns to
  running only when no reason remains. `reflex` clears on the next non-fallback answer; while it is the ONLY reason
  the wake-up filter fires a heartbeat-only **Reflex probe** (otherwise nothing would ever call Reflex again — a
  deadlock). `preflight` and `unprotected` are sticky until restart / operator review. Leaving PAUSED_DAILY lands
  in DEGRADED, not running, while any reason remains.
- L8 equity is the **liquidation value**: positions are marked at mid minus exit fee and slippage.
- **Δ01-8:** `PAUSED_REVIEW` (spec 01) is replaced by `REDUCE_ONLY` per L8.
- LIVE is unreachable in this build: no live adapter exists, so `live_guard` fails → REFUSED.

---

## 9. Security & Secrets
- Secrets come only from env (`.env` locally; systemd `EnvironmentFile` mode 0600 on Ubuntu). The Jev key is a `SecretStr`, never logged or journaled. The recorder needs **no** secrets.
- TLS: `truststore.inject_into_ssl()` at startup (this PC intercepts TLS). Preflight self-tests the Jev and feed hosts. Verification is never disabled.
- Review writes only under `candidates/` and `reports/` (path-traversal guard). Nothing writes to `research/`.

## 10. Test Seams
- `Clock` → `ReplayClock`; `MarketDataFeed` → in-memory/`ReplayFeed`; `AsyncTypeSafeClient` → a fake with scripted per-call answers and delays.
- `ExchangeAdapter` → `PaperExchange` (with injectable failures for stop placement); `Journal` on `tmp_path`.
- Pure modules (`features`, `brackets`, `kelly`, `gates`, `mapper`, `ensemble`, `circuit_breakers`, `brier`, `calibrate_fit`, `bracket_labeler`) are tested with hand-computed values.

## 11. Dependencies (`pyproject.toml`)
Runtime: `pydantic` 2.12.x, `typesafe-sdk==0.7.6`, `websockets` ≥ 16, `httpx` ≥ 0.28, `numpy` ≥ 2.2, `truststore`. The recorder uses only the non-numpy subset.
Dev: `pytest` ≥ 9, `pytest-asyncio` ≥ 1.4, `hypothesis`.
No sklearn or pandas at runtime. `uv.lock` pins exact versions.

## 12. Changes vs spec 01 (Δ01) and self-review

| # | Change | Why |
|---|---|---|
| Δ01-1 | `ReflexRaw` gains disagreement, consensus, abstention, measured-token fields | L4, L6 |
| Δ01-2 | Bars built from trades (ADR-0006) | determinism |
| Δ01-3 | ADRs inline | fewer files |
| Δ01-4 | `config/*.toml` and `.env.example` move to Phase 4a; their schemas are in `specs/schemas.py` now | Phase 2/3 scope |
| Δ01-5 | `snap/1` trimmed key set; int bp except `ema20_slope_bp`, `spread_bp`, `fund_8h_bp` (1 dp) | measured 340 tokens; L6 |
| Δ01-6 | Market-data source decided; cost profiles renamed and locked (`uk_spot_limit`, `uk_spot_market`, `perps`) | ADR-0001, L2 |
| Δ01-7 | Direction tie-break → `FLAT` | determinism |
| Δ01-8 | Drawdown ladder per L8: 5 % = Kelly 0.125 **and** caps × 0.5 (was "risk × 0.5"); 10 % = `REDUCE_ONLY` + Brain escalation (was `PAUSED_REVIEW`); 3 % daily = flatten + halt to next UTC day | L8 |
| Δ01-9 | `long_only` flag replaced by `ALLOW_SHORT_PERPS` (env, exact `"true"`); shorts additionally require a perp cost profile. `ALLOW_SHORT_PERPS=true` with a spot profile → `ConfigError` at startup. | L1 |
| Δ01-10 | `src/app/` split into `src/recorder/` + `src/trader/` (+ `src/backtest` and `src/review` entry points); shared `src/marketdata/` | L9 |
| Δ01-11 | Consensus abstention (`min_direction_consensus = 0.8`) added alongside the approved `pmax_std > 0.08` veto | L4 |
| Δ01-12 | Max state tokens 400 → **360**, with `MAX_STATE_CHARS = 504` at 1.40 chars/token plus a runtime measured check | L6 |
| Δ01-13 | Snapshot keys shortened: `vs_vwap_bp, ema20_slope, rv_1h_pct, rv_24h_pct, atr_bp, rng_pctl_30d, obi, obi_d5m, depth_vs_7d, taker_buy, big_prints, fund_z, oi_1h_pct, oi_24h_pct`. Definitions are unchanged from spec 01 §4.1 (e.g. `rv_*_pct` is still annualised). | rev 2 names cost 366 tokens on a volatile snapshot (§1.1) |

**Self-review.**
- *Coverage:* every spec 01 requirement and L1–L10 maps to a module (causality → `state.causal` + envelope validator; gates → `risk.gates`; SL/TP → `risk.brackets` + `Authorization` + `OrderManager`; ladder → `risk.circuit_breakers` + `limits.effective_limits` + `execution.mode`; consensus → `reflex.ensemble`/`mapper`; services → `recorder`/`trader`).
- *Placeholders:* none in the tree.
- *Consistency:* names match `specs/schemas.py`.
- *YAGNI:* no live adapter, tax ledger or metrics server.
- *Open risks:* (1) UK spot fees vs bracket economics (ADR-0007); (2) the Hyperliquid L2 archive is irregular, so the recorder must go to Ubuntu first; (3) the Kraken spot recorder is needed before any UK live fills are trusted.
