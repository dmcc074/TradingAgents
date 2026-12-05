"""Canonical typed contracts for the trading system.

Source of truth for: spec 01 §3/§4 (rev 2) and architecture 02 §0/§6.
Runtime code imports these types; it never redefines them.

Invariants marked MUST are operator-locked (02 §0, L1–L10). Changing them requires a
candidate proposal, passing regression tests, and operator approval (CLAUDE.md).
"""

from __future__ import annotations

import hashlib
import math
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import Annotated, Any, ClassVar, Final, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

# ----------------------------------------------------------------------------- constants
REFLEX_SCHEMA_VERSION: Final = "reflex/1"
SNAPSHOT_VERSION: Final = "snap/1"
ENVELOPE_VERSION: Final = "envelope/1"
QUESTION_SET_VERSION: Final = "qset/1"

DECISION_INTERVAL_S: Final = 300            # L3: 5 m candle close (MUST)
ENSEMBLE_K: Final = 5                       # L4: 5-call ensemble (MUST)
MAX_STATE_TOKENS: Final = 360               # L6 (MUST)
CONSERVATIVE_CHARS_PER_TOKEN: Final = 1.40  # densest measured on Jev: 1.404 (max-width snapshot); = 7/5
MAX_STATE_CHARS: Final = (MAX_STATE_TOKENS * 7) // 5   # 504 — integer arithmetic, no float rounding
PROB_SUM_TOL: Final = 0.011                 # Jev rounds probabilities to 2 dp

STRICT = ConfigDict(strict=True, extra="forbid", frozen=True)

Prob = Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
Finite = Annotated[float, Field(allow_inf_nan=False)]
Sha256Hex = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


# ----------------------------------------------------------------------------- enums
class Regime(StrEnum):
    TRENDING = "trending"
    MEAN_REVERTING = "mean_reverting"
    HIGH_VOL = "high_vol"
    CRISIS = "crisis"


class Direction(StrEnum):
    LONG = "long"
    SHORT = "short"
    FLAT = "flat"


class RiskState(StrEnum):
    SAFE = "safe"
    CAUTION = "caution"
    DANGER = "danger"


class Session(StrEnum):
    ASIA = "asia"
    EU = "eu"
    US = "us"


class PositionSide(StrEnum):
    FLAT = "flat"
    LONG = "long"
    SHORT = "short"


class ExecutionMode(StrEnum):
    PAPER = "paper"
    LIVE = "live"


class Mode(StrEnum):
    BOOT = "BOOT"
    PREFLIGHT = "PREFLIGHT"
    PAPER_RUNNING = "PAPER_RUNNING"
    LIVE_RUNNING = "LIVE_RUNNING"
    DEGRADED = "DEGRADED"
    PAUSED_DAILY = "PAUSED_DAILY"
    REDUCE_ONLY = "REDUCE_ONLY"
    HALTED = "HALTED"
    REFUSED = "REFUSED"


class DrawdownTier(StrEnum):
    NONE = "none"
    STEP_DOWN = "step_down"      # ≥ 5 %
    REDUCE_ONLY = "reduce_only"  # ≥ 10 %
    HALT = "halt"                # ≥ 15 %


class FallbackReason(StrEnum):
    TIMEOUT = "timeout"
    INSUFFICIENT_SAMPLES = "insufficient_samples"
    MALFORMED = "malformed"
    AUTH = "auth"
    RATE_LIMITED = "rate_limited"
    TOKEN_BUDGET = "token_budget"
    UNEXPECTED = "unexpected"


class AbstainReason(StrEnum):
    LOW_CONSENSUS = "low_consensus"
    UNSTABLE = "unstable"


class ReasonCode(StrEnum):
    PASSED = "PASSED"
    G0_MODE = "G0_MODE"
    G0_KILL_SWITCH = "G0_KILL_SWITCH"
    G0_REDUCE_ONLY = "G0_REDUCE_ONLY"
    G1_SNAPSHOT_INVALID = "G1_SNAPSHOT_INVALID"
    G2_NON_JEV_SOURCE = "G2_NON_JEV_SOURCE"
    G3_ESCALATE_LOW_CONFIDENCE = "G3_ESCALATE_LOW_CONFIDENCE"
    G3_ESCALATE_CRISIS = "G3_ESCALATE_CRISIS"
    G4_FLAT = "G4_FLAT"
    G4_SHORT_NOT_ALLOWED = "G4_SHORT_NOT_ALLOWED"
    G5_CONFIDENCE = "G5_CONFIDENCE"
    G6_SETUP_QUALITY = "G6_SETUP_QUALITY"
    G7_TOXIC_FLOW = "G7_TOXIC_FLOW"
    G8_RISK_STATE_MODEL = "G8_RISK_STATE_MODEL"
    G8_RISK_STATE_CODE = "G8_RISK_STATE_CODE"
    G9_POSITION_OPEN = "G9_POSITION_OPEN"
    G9_COOLDOWN = "G9_COOLDOWN"
    G9_MAX_ENTRIES = "G9_MAX_ENTRIES"
    G10_DAILY_LOSS = "G10_DAILY_LOSS"
    G10_DRAWDOWN = "G10_DRAWDOWN"
    G11_NOT_CALIBRATED = "G11_NOT_CALIBRATED"
    G11_NO_EDGE = "G11_NO_EDGE"
    G12_SIZE_BELOW_MIN = "G12_SIZE_BELOW_MIN"
    G12_LIQUIDATION_BUFFER = "G12_LIQUIDATION_BUFFER"
    G13_SPREAD = "G13_SPREAD"
    G13_DEPTH = "G13_DEPTH"


class Severity(StrEnum):
    INFO = "info"
    WARN = "warn"
    CRITICAL = "critical"


# ----------------------------------------------------------------------------- helpers
def estimate_state_tokens(n_chars: int) -> int:
    """Conservative Jev token estimate for the serialised state: ceil(n_chars / 1.40), in exact integers."""
    return -(-(n_chars * 5) // 7)


def _is_utc_aligned(ts: datetime, interval_s: int) -> bool:
    epoch = ts.astimezone(timezone.utc).timestamp()
    return ts.microsecond == 0 and int(epoch) % interval_s == 0 and float(int(epoch)) == epoch


def _prob_map_ok(m: dict[Any, float], keys: set[Any]) -> bool:
    return set(m.keys()) == keys and abs(sum(m.values()) - 1.0) <= PROB_SUM_TOL


def direction_confidence(probs: dict[Direction, float]) -> float:
    """Jev Choice confidence for n=3 options: (p_max − 1/n) / (1 − 1/n)."""
    n = len(probs)
    p_max = max(probs.values())
    return max(0.0, (p_max - 1.0 / n) / (1.0 - 1.0 / n))


def direction_argmax(probs: dict[Direction, float]) -> Direction:
    """Argmax with deterministic tie-break: any tie for the top probability → FLAT (Δ01-7)."""
    top = max(probs.values())
    winners = [d for d, p in probs.items() if math.isclose(p, top, abs_tol=1e-12)]
    return winners[0] if len(winners) == 1 else Direction.FLAT


class _Precise(BaseModel):
    """Base for snapshot blocks: floats must already be rounded to their declared precision."""

    model_config = STRICT
    DECIMALS: ClassVar[dict[str, int]] = {}

    @model_validator(mode="after")
    def _check_precision(self) -> "_Precise":
        for name, dp in self.DECIMALS.items():
            v = getattr(self, name)
            if round(v, dp) != v:
                raise ValueError(f"{name}={v!r} exceeds {dp} decimal places")
            if v == 0.0 and math.copysign(1.0, v) < 0:
                raise ValueError(f"{name} is negative zero; normalise to 0.0")
        return self


BP = Annotated[int, Field(ge=-9999, le=9999)]
Z = Annotated[float, Field(ge=-9.9, le=9.9, allow_inf_nan=False)]


# ----------------------------------------------------------------------------- model-visible snapshot (snap/1)
class SnapPx(_Precise):
    DECIMALS: ClassVar[dict[str, int]] = {"ema20_slope": 1}
    r_5m_bp: BP
    r_1h_bp: BP
    r_4h_bp: BP
    vs_vwap_bp: BP
    vs_ema50_bp: BP
    ema20_slope: Annotated[float, Field(ge=-999.9, le=999.9, allow_inf_nan=False)]


class SnapVol(_Precise):
    DECIMALS: ClassVar[dict[str, int]] = {
        "rv_1h_pct": 1, "rv_24h_pct": 1, "rv_ratio": 2, "rng_pctl_30d": 2,
    }
    rv_1h_pct: Annotated[float, Field(ge=0.0, le=9999.9, allow_inf_nan=False)]
    rv_24h_pct: Annotated[float, Field(ge=0.0, le=9999.9, allow_inf_nan=False)]
    rv_ratio: Annotated[float, Field(ge=0.0, le=99.99, allow_inf_nan=False)]
    atr_bp: Annotated[int, Field(ge=0, le=9999)]
    rng_pctl_30d: Prob


class SnapFlow(_Precise):
    DECIMALS: ClassVar[dict[str, int]] = {
        "spread_bp": 1, "obi": 2, "obi_d5m": 2, "depth_vs_7d": 2,
        "taker_buy": 2, "trades_z": 1, "vol_z": 1,
    }
    spread_bp: Annotated[float, Field(ge=0.0, le=999.9, allow_inf_nan=False)]
    obi: Annotated[float, Field(ge=-1.0, le=1.0, allow_inf_nan=False)]
    obi_d5m: Annotated[float, Field(ge=-2.0, le=2.0, allow_inf_nan=False)]
    depth_vs_7d: Annotated[float, Field(ge=0.0, le=99.99, allow_inf_nan=False)]
    taker_buy: Prob
    trades_z: Z
    vol_z: Z
    big_prints: Annotated[int, Field(ge=0, le=99)]


class SnapDeriv(_Precise):
    DECIMALS: ClassVar[dict[str, int]] = {
        "fund_8h_bp": 1, "fund_z": 1, "oi_1h_pct": 1, "oi_24h_pct": 1,
    }
    fund_8h_bp: Annotated[float, Field(ge=-999.9, le=999.9, allow_inf_nan=False)]
    fund_z: Z
    oi_1h_pct: Annotated[float, Field(ge=-999.9, le=999.9, allow_inf_nan=False)]
    oi_24h_pct: Annotated[float, Field(ge=-999.9, le=999.9, allow_inf_nan=False)]
    basis_bp: BP


class SnapPos(_Precise):
    DECIMALS: ClassVar[dict[str, int]] = {"upnl_r": 2}
    side: PositionSide
    upnl_r: Annotated[float, Field(ge=-99.99, le=99.99, allow_inf_nan=False)]
    bars_held: Annotated[int, Field(ge=0, le=9999)]


class ModelSnapshot(BaseModel):
    """Exactly what Jev sees. No symbol, no absolute time, no absolute price (anti-memorisation)."""

    model_config = STRICT
    sess: Session
    px: SnapPx
    vol: SnapVol
    flow: SnapFlow
    deriv: SnapDeriv
    pos: SnapPos


class SnapshotEnvelope(BaseModel):
    """Code-only wrapper; never sent to the model. Second line of defence for causality (L6, spec 01 §4.3)."""

    model_config = STRICT
    schema_version: Literal["envelope/1"] = "envelope/1"
    snapshot_id: Sha256Hex
    symbol: Annotated[str, Field(min_length=1, max_length=32)]
    as_of_ts: AwareDatetime
    built_ts: AwareDatetime
    weekend: bool
    model_snapshot: ModelSnapshot
    serialized: Annotated[str, Field(min_length=2, max_length=MAX_STATE_CHARS)]
    feature_event_ts: dict[str, AwareDatetime]
    feature_recv_ts: dict[str, AwareDatetime]
    max_staleness_ms: Annotated[int, Field(ge=0)]
    data_gaps: Annotated[int, Field(ge=0)]

    @model_validator(mode="after")
    def _causal(self) -> "SnapshotEnvelope":
        if not _is_utc_aligned(self.as_of_ts, DECISION_INTERVAL_S):
            raise ValueError("as_of_ts must be a 5-minute UTC boundary")
        if self.built_ts < self.as_of_ts:
            raise ValueError("causality: built_ts < as_of_ts")
        if not self.feature_event_ts:
            raise ValueError("feature_event_ts must not be empty")
        if set(self.feature_event_ts) != set(self.feature_recv_ts):
            raise ValueError("feature_event_ts and feature_recv_ts keys differ")
        for name, ts in self.feature_event_ts.items():
            if ts > self.as_of_ts:
                raise ValueError(f"causality: feature {name!r} event_ts {ts} > as_of_ts {self.as_of_ts}")
        for name, ts in self.feature_recv_ts.items():
            if ts > self.built_ts:
                raise ValueError(f"causality: feature {name!r} recv_ts {ts} > built_ts {self.built_ts}")
        if hashlib.sha256(self.serialized.encode("ascii")).hexdigest() != self.snapshot_id:
            raise ValueError("snapshot_id != sha256(serialized)")
        if estimate_state_tokens(len(self.serialized)) > MAX_STATE_TOKENS:
            raise ValueError("serialized snapshot exceeds the 360-token budget (L6)")
        return self


# ----------------------------------------------------------------------------- reflex decision (reflex/1)
class ReflexRaw(BaseModel):
    """Ensemble-aggregated model output (means over successful samples) plus disagreement metrics."""

    model_config = STRICT
    question_set_version: Literal["qset/1"] = "qset/1"
    regime_probs: dict[Regime, Prob]
    direction_probs: dict[Direction, Prob]
    direction_confidence_vendor: Prob             # mean of per-sample vendor confidences
    toxic_noul: Prob
    setup_score: Annotated[float, Field(ge=0.0, le=3.0, allow_inf_nan=False)]
    setup_probs: Annotated[list[Prob], Field(min_length=4, max_length=4)]
    risk_probs: dict[RiskState, Prob]
    samples_requested: Annotated[int, Field(ge=1)]
    samples_ok: Annotated[int, Field(ge=3)]       # < 3 never produces a non-fallback decision
    direction_disagreement: Prob                  # pairwise argmax disagreement (first-class metric)
    direction_consensus: Prob                     # modal argmax share
    regime_disagreement: Prob
    direction_pmax_std: Annotated[float, Field(ge=0.0, allow_inf_nan=False)]
    toxic_noul_std: Annotated[float, Field(ge=0.0, allow_inf_nan=False)]
    abstain_reason: AbstainReason | None
    latency_ms: Annotated[int, Field(ge=0)]
    input_tokens: Annotated[int, Field(ge=0)]
    state_tokens_measured: Annotated[int, Field(ge=0, le=MAX_STATE_TOKENS)] | None

    @model_validator(mode="after")
    def _consistent(self) -> "ReflexRaw":
        if self.samples_ok > self.samples_requested:
            raise ValueError("samples_ok > samples_requested")
        if not _prob_map_ok(self.regime_probs, set(Regime)):
            raise ValueError("regime_probs must cover all regimes and sum to 1")
        if not _prob_map_ok(self.direction_probs, set(Direction)):
            raise ValueError("direction_probs must cover long/short/flat and sum to 1")
        if not _prob_map_ok(self.risk_probs, set(RiskState)):
            raise ValueError("risk_probs must cover safe/caution/danger and sum to 1")
        if abs(sum(self.setup_probs) - 1.0) > PROB_SUM_TOL:
            raise ValueError("setup_probs must sum to 1")
        return self


class ReflexDecision(BaseModel):
    """The six judged fields. Contains NO price, size, stop or take-profit fields (L7)."""

    model_config = STRICT
    schema_version: Literal["reflex/1"] = "reflex/1"
    decision_id: UUID
    snapshot_id: Sha256Hex
    symbol: Annotated[str, Field(min_length=1, max_length=32)]
    as_of_ts: AwareDatetime
    decision_ts: AwareDatetime
    source: Literal["jev", "rule_baseline", "random_control", "fallback"]   # only "jev" may trade (gate G2)
    model_id: str | None
    fallback_reason: FallbackReason | None = None
    regime: Regime
    direction: Direction
    confidence: Prob
    toxic_flow: bool
    setup_quality: Annotated[int, Field(ge=0, le=3)]
    risk_state: RiskState
    raw: ReflexRaw | None

    @model_validator(mode="after")
    def _invariants(self) -> "ReflexDecision":
        if self.decision_ts < self.as_of_ts:
            raise ValueError("causality: decision_ts < as_of_ts")
        if self.source == "fallback":
            canonical = (
                self.direction is Direction.FLAT and self.confidence == 0.0 and self.toxic_flow
                and self.setup_quality == 0 and self.risk_state is RiskState.DANGER
                and self.regime is Regime.CRISIS and self.raw is None and self.fallback_reason is not None
            )
            if not canonical:
                raise ValueError("fallback decision must be the canonical fail-closed HOLD")
            return self
        if self.fallback_reason is not None:
            raise ValueError("fallback_reason only allowed when source == 'fallback'")
        if self.raw is None:
            raise ValueError("non-fallback decision requires raw output")
        if self.source == "jev":
            if self.model_id is None or "latest" in self.model_id or "preview" in self.model_id:
                raise ValueError("jev decisions must carry a pinned model_id (no alias)")
            if self.raw.samples_requested != ENSEMBLE_K:
                raise ValueError(f"jev decisions must request exactly {ENSEMBLE_K} samples (L4)")
        expected_conf = direction_confidence(self.raw.direction_probs)
        if not math.isclose(self.confidence, expected_conf, abs_tol=1e-9):
            raise ValueError("confidence must equal (p_max − 1/3)/(2/3) of mean direction_probs")
        if self.raw.abstain_reason is not None:
            if self.direction is not Direction.FLAT:
                raise ValueError("abstained decision must be FLAT (hold)")
        elif self.direction is not direction_argmax(self.raw.direction_probs):
            raise ValueError("direction must equal argmax(direction_probs) (tie → FLAT)")
        return self


# ----------------------------------------------------------------------------- risk / audit records
class GateResult(BaseModel):
    model_config = STRICT
    decision_id: UUID
    passed: bool
    reason: ReasonCode
    detail: str = ""
    escalate: bool = False

    @model_validator(mode="after")
    def _consistent(self) -> "GateResult":
        if self.passed != (self.reason is ReasonCode.PASSED):
            raise ValueError("passed must be True iff reason == PASSED")
        if self.reason in (ReasonCode.G3_ESCALATE_LOW_CONFIDENCE, ReasonCode.G3_ESCALATE_CRISIS) and not self.escalate:
            raise ValueError("G3 rejections must escalate")
        return self


class EscalationEvent(BaseModel):
    model_config = STRICT
    kind: Literal[
        "low_confidence", "crisis", "fallback", "risk_danger", "kill_switch", "drawdown_halt",
        "brain_review_drawdown", "drawdown_step_down", "daily_loss_halt", "reconciliation",
        "disagreement_high", "token_budget", "stop_missing",
    ]
    severity: Severity
    symbol: str | None
    decision_id: UUID | None
    ts: AwareDatetime
    detail: str
    dedupe_key: str


class FillRecord(BaseModel):
    model_config = STRICT
    fill_id: str
    client_order_id: str
    symbol: str
    side: Literal["buy", "sell"]
    qty: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    price: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    fee: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    liquidity: Literal["maker", "taker"]
    ts: AwareDatetime


class PositionRecord(BaseModel):
    model_config = STRICT
    symbol: str
    side: PositionSide
    qty: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    entry_px: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    stop_px: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None
    tp_px: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None
    opened_ts: AwareDatetime


class ModeTransition(BaseModel):
    model_config = STRICT
    ts: AwareDatetime
    from_mode: Mode
    to_mode: Mode
    reason: str


class RawEvent(BaseModel):
    model_config = STRICT
    source: Literal["hyperliquid", "binance", "kraken", "synthetic"]
    channel: Literal["l2Book", "bbo", "trades", "candle", "assetCtx", "gap"]   # bbo: measured ~3/s vs l2Book ~1/10 s
    symbol: str
    event_ts: AwareDatetime
    recv_ts: AwareDatetime
    seq: Annotated[int, Field(ge=0)]
    payload: dict[str, Any]


class RecorderStatus(BaseModel):
    model_config = STRICT
    ts: AwareDatetime
    started_ts: AwareDatetime
    last_event_ts: dict[str, AwareDatetime]      # key: f"{symbol}:{channel}"
    events_total: Annotated[int, Field(ge=0)]
    reconnects: Annotated[int, Field(ge=0)]
    gaps: Annotated[int, Field(ge=0)]
    disk_free_gb: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    healthy: bool


# ----------------------------------------------------------------------------- configuration (MUST invariants)
class RiskLimits(BaseModel):
    """L8 risk ladder and spec 01 §5.1 limits. Validators enforce the locked values."""

    model_config = STRICT
    daily_loss_limit: Annotated[float, Field(gt=0, le=0.03)] = 0.03
    caution_daily_loss: Annotated[float, Field(gt=0)] = 0.02     # code risk state CAUTION (gate G8) [DEFAULT]
    dd_step_down: Annotated[float, Field(gt=0)] = 0.05
    dd_reduce_only: Annotated[float, Field(gt=0)] = 0.10
    dd_halt: Annotated[float, Field(gt=0, le=0.15)] = 0.15
    step_down_clear_below: Annotated[float, Field(gt=0)] = 0.03
    kelly_multiplier: Annotated[float, Field(gt=0, le=0.25)] = 0.25
    step_down_kelly_multiplier: Annotated[float, Field(gt=0, le=0.125)] = 0.125
    step_down_cap_factor: Annotated[float, Field(gt=0, le=0.5)] = 0.5
    max_risk_per_trade: Annotated[float, Field(gt=0, le=0.01)] = 0.005
    max_symbol_notional_frac: Annotated[float, Field(gt=0, le=1.0)] = 1.0
    max_gross_notional_frac: Annotated[float, Field(gt=0, le=1.5)] = 1.5
    max_leverage: Annotated[float, Field(ge=1.0, le=3.0)] = 3.0
    liquidation_buffer_mult: Annotated[float, Field(ge=3.0)] = 3.0
    max_concurrent_positions: Annotated[int, Field(ge=1, le=2)] = 2
    max_entries_per_day: Annotated[int, Field(ge=1, le=12)] = 12
    cooldown_bars_after_loss: Annotated[int, Field(ge=0)] = 3
    consecutive_loss_pause_n: Annotated[int, Field(ge=1)] = 3
    consecutive_loss_pause_min: Annotated[int, Field(ge=0)] = 60
    max_spread_bp: Annotated[float, Field(gt=0, le=3.0)] = 3.0
    min_depth_mult: Annotated[float, Field(ge=5.0)] = 5.0
    stop_deadline_s: Annotated[float, Field(gt=0, le=2.0)] = 2.0
    confidence_gate: Annotated[float, Field(ge=0.80, lt=1.0)] = 0.80     # strict '>' in gate
    escalation_confidence: Annotated[float, Field(ge=0.60, lt=1.0)] = 0.60
    min_setup_quality: Annotated[int, Field(ge=2, le=3)] = 2
    edge_buffer: Annotated[float, Field(ge=0.0)] = 0.03
    calibration_min_n: Annotated[int, Field(ge=300)] = 300
    cold_start_paper_risk: Annotated[float, Field(gt=0, le=0.001)] = 0.001

    @model_validator(mode="after")
    def _ladder(self) -> "RiskLimits":
        if not (self.dd_step_down < self.dd_reduce_only < self.dd_halt):
            raise ValueError("drawdown ladder must satisfy step_down < reduce_only < halt")
        if (self.dd_step_down, self.dd_reduce_only, self.dd_halt) != (0.05, 0.10, 0.15):
            raise ValueError("drawdown ladder is locked at 5 % / 10 % / 15 % (L8)")
        if self.daily_loss_limit != 0.03:
            raise ValueError("daily loss limit is locked at 3 % (L8)")
        if not self.caution_daily_loss < self.daily_loss_limit:
            raise ValueError("caution_daily_loss must be below daily_loss_limit")
        if not self.step_down_clear_below < self.dd_step_down:
            raise ValueError("step_down_clear_below must be below dd_step_down (hysteresis)")
        if self.step_down_kelly_multiplier > self.kelly_multiplier / 2 + 1e-12:
            raise ValueError("step-down Kelly must be at most half of base Kelly (L8)")
        return self


class CostScenario(BaseModel):
    """Cost profile (02 ADR-0007). Fees in basis points; sources are primary URLs with retrieval date."""

    model_config = STRICT
    name: Literal["uk_spot_limit", "uk_spot_market", "perps"]
    venue_kind: Literal["spot", "perp"]
    maker_bp: Annotated[float, Field(ge=0, le=500, allow_inf_nan=False)]
    taker_bp: Annotated[float, Field(ge=0, le=500, allow_inf_nan=False)]
    entry_liquidity: Literal["maker", "taker"]
    exit_liquidity: Literal["taker"] = "taker"
    slippage_bp: Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)] = 1.0
    funding_interval_s: Annotated[int, Field(gt=0)] | None = None
    source_url: str
    retrieved: str

    @model_validator(mode="after")
    def _kind(self) -> "CostScenario":
        if (self.venue_kind == "perp") != (self.name == "perps"):
            raise ValueError("only the 'perps' profile is a perp venue")
        return self


class StrategyConfig(BaseModel):
    model_config = STRICT
    decision_interval_s: Literal[300] = 300                       # L3 locked
    stop_atr_mult: Annotated[float, Field(gt=0)] = 1.5
    stop_min_bp: Annotated[float, Field(gt=0)] = 25.0
    stop_max_bp: Annotated[float, Field(gt=0)] = 250.0
    tp_stop_ratio: Annotated[float, Field(gt=0)] = 2.0
    horizon_bars: Annotated[int, Field(ge=1)] = 12
    cost_profile: Literal["uk_spot_limit", "uk_spot_market", "perps"] = "uk_spot_market"
    allow_short_perps: bool = False                               # from env ALLOW_SHORT_PERPS (exact "true")

    @model_validator(mode="after")
    def _shorts(self) -> "StrategyConfig":
        if self.stop_min_bp >= self.stop_max_bp:
            raise ValueError("stop_min_bp must be < stop_max_bp")
        if self.allow_short_perps and self.cost_profile != "perps":
            raise ValueError("ALLOW_SHORT_PERPS=true requires the 'perps' cost profile (L1)")
        return self

    @property
    def shorts_allowed(self) -> bool:
        return self.allow_short_perps and self.cost_profile == "perps"


class ReflexConfig(BaseModel):
    model_config = STRICT
    model_id: Annotated[str, Field(pattern=r"^jev-\d+\.\d+\.\d+$")] = "jev-1.14.0"
    question_set_version: Literal["qset/1"] = "qset/1"
    k: Literal[5] = 5                                             # L4 locked
    min_ok: Annotated[int, Field(ge=3, le=5)] = 3
    per_call_timeout_s: Annotated[float, Field(gt=0, le=1.5)] = 1.2
    budget_s: Annotated[float, Field(gt=0, le=1.5)] = 1.5
    max_state_tokens: Annotated[int, Field(gt=0, le=MAX_STATE_TOKENS)] = MAX_STATE_TOKENS


class MapperThresholds(BaseModel):
    model_config = STRICT
    crisis_p: Prob = 0.25
    toxic_noul: Prob = 0.30
    setup_quantile: Prob = 0.60
    danger_p: Prob = 0.25
    caution_plus_danger_p: Prob = 0.50
    min_direction_consensus: Annotated[float, Field(ge=0.8, le=1.0)] = 0.8   # L4: ≥ 4 of 5
    max_direction_pmax_std: Annotated[float, Field(gt=0, le=0.08)] = 0.08


class WakeupConfig(BaseModel):
    model_config = STRICT
    ret_sigma_mult: Annotated[float, Field(gt=0)] = 1.5
    vol_z: Annotated[float, Field(gt=0)] = 2.0
    rv_ratio_low: Annotated[float, Field(gt=0)] = 0.7
    rv_ratio_high: Annotated[float, Field(gt=0)] = 1.5
    obi_shift: Annotated[float, Field(gt=0, le=2.0)] = 0.30
    depth_thin: Annotated[float, Field(gt=0)] = 0.7
    fund_z: Annotated[float, Field(gt=0)] = 2.0
    oi_d1h_pct: Annotated[float, Field(gt=0)] = 2.0
    heartbeat_min: Annotated[int, Field(gt=0)] = 60

    @model_validator(mode="after")
    def _order(self) -> "WakeupConfig":
        if not self.rv_ratio_low < 1.0 < self.rv_ratio_high:
            raise ValueError("rv_ratio_low < 1 < rv_ratio_high")
        return self


class CalibrationArtifact(BaseModel):
    model_config = STRICT
    model_id: str
    question_set_version: str
    fitted_ts: AwareDatetime
    fit_window_start: AwareDatetime
    fit_window_end: AwareDatetime
    n_total: Annotated[int, Field(ge=0)]
    n_by_regime: dict[Regime, Annotated[int, Field(ge=0)]]
    prior_p: Prob = 0.45
    prior_m: Annotated[int, Field(ge=0)] = 50
    x_knots: list[Prob]
    y_knots: list[Prob]
    by_regime: dict[Regime, tuple[list[Prob], list[Prob]]] = {}

    @model_validator(mode="after")
    def _monotone(self) -> "CalibrationArtifact":
        if len(self.x_knots) != len(self.y_knots) or len(self.x_knots) < 2:
            raise ValueError("knots must be paired, ≥ 2")
        if any(b < a for a, b in zip(self.x_knots, self.x_knots[1:])):
            raise ValueError("x_knots must be non-decreasing")
        if any(b < a for a, b in zip(self.y_knots, self.y_knots[1:])):
            raise ValueError("isotonic map must be non-decreasing")
        if self.fit_window_end < self.fit_window_start:
            raise ValueError("fit window reversed")
        return self


def max_staleness(group: Literal["book", "depth", "trades", "ctx"]) -> timedelta:
    """Spec 01 §4.3 rule 8. 'book' = top of book (bbo, ~3 updates/s); 'depth' = L5 book (Hyperliquid pushes
    l2Book only every ~10 s, measured 2026-12-05) [DEFAULT 15 s]."""
    return {"book": timedelta(seconds=5), "depth": timedelta(seconds=15), "trades": timedelta(seconds=5),
            "ctx": timedelta(seconds=120)}[group]
