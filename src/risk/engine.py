"""RiskEngine: the only issuer of Authorizations (L7, L8, spec 01 §5). The model cannot override anything here.

authorize(): ladder-effective limits → code-owned bracket → cost-aware fractional Kelly → gates G0–G13 →
Authorization (with stop and TP) or the failing GateResult. on_tick(): updates the L8 monitors and returns the
ladder actions for the trader to execute. Any exception inside authorize() is surfaced to the caller, which
fails closed (02 §7: risk layer exception → HALTED).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Mapping

from specs.schemas import (
    DECISION_INTERVAL_S,
    Direction,
    DrawdownTier,
    ExecutionMode,
    GateResult,
    Mode,
    ReasonCode,
    ReflexDecision,
    RiskLimits,
    SnapshotEnvelope,
    StrategyConfig,
)
from src.common.clock import Clock
from src.common.config import Settings
from src.common.errors import ConfigError
from src.execution.costs import CostModel
from src.execution.portfolio import PortfolioView
from src.risk.authorization import Authorization, _issue
from src.risk.brackets import compute_bracket
from src.risk.calibration import Calibrator
from src.risk.circuit_breakers import (
    CooldownTracker,
    DailyLossMonitor,
    DrawdownMonitor,
    RiskAction,
    code_risk_state,
    ladder_actions,
    next_utc_midnight,
)
from src.risk.gates import GateContext, evaluate_gates
from src.risk.kelly import SizingResult, payoff_ratio, size_position
from src.risk.kill_switch import KillSwitch
from src.risk.limits import effective_limits
from src.state.orderbook import depth_notional, spread_bp
from src.state.types import BookSnapshot


@dataclass(frozen=True)
class InstrumentSpec:
    lot_size: float = 1e-5          # [DEFAULT] placeholder until the live venue's instrument metadata is fetched
    min_notional: float = 10.0      # [DEFAULT]


class RiskEngine:
    def __init__(self, limits: RiskLimits, strategy: StrategyConfig, settings: Settings, calibrator: Calibrator,
                 kill_switch: KillSwitch, costs: CostModel, dd: DrawdownMonitor, daily: DailyLossMonitor,
                 cooldowns: CooldownTracker, clock: Clock, *,
                 instruments: Mapping[str, InstrumentSpec] | None = None,
                 allowed_sources: frozenset[str] = frozenset({"jev"})) -> None:
        if settings.execution_mode is ExecutionMode.LIVE and allowed_sources != frozenset({"jev"}):
            raise ConfigError("only Jev decisions may trade in LIVE (gate G2)")
        self.limits = limits
        self.strategy = strategy
        self.settings = settings
        self.calibrator = calibrator
        self.kill_switch = kill_switch
        self.costs = costs
        self.dd = dd
        self.daily = daily
        self.cooldowns = cooldowns
        self.clock = clock
        self.instruments = dict(instruments or {})
        self.allowed_sources = allowed_sources
        self.degraded = False
        self._entries: dict[datetime, int] = {}

    # ------------------------------------------------------------------ helpers
    def _day(self, ts: datetime) -> datetime:
        return next_utc_midnight(ts) - timedelta(days=1)

    def entries_today(self, now: datetime) -> int:
        return self._entries.get(self._day(now), 0)

    def export_entries(self) -> dict[str, int]:
        return {d.isoformat(): n for d, n in sorted(self._entries.items())}

    def restore_entries(self, d: Mapping[str, int]) -> None:
        self._entries = {datetime.fromisoformat(k): int(v) for k, v in d.items()}

    def _sizing(self, decision: ReflexDecision, env: SnapshotEnvelope, portfolio: PortfolioView, entry_px: float,
                stop_frac: float, tp_frac: float) -> SizingResult:
        cost = self.costs.round_trip_cost_frac(funding_8h_bp=env.model_snapshot.deriv.fund_8h_bp,
                                               horizon_s=self.strategy.horizon_bars * DECISION_INTERVAL_S,
                                               side=decision.direction)
        b = payoff_ratio(stop_frac, tp_frac, cost)
        p_dir = decision.raw.direction_probs[decision.direction] if decision.raw is not None else 0.0
        p_cal = self.calibrator.p_cal(p_dir, decision.regime) if self.calibrator.is_ready(
            self.limits.calibration_min_n) else None
        inst = self.instruments.get(env.symbol, InstrumentSpec())
        cold = self.limits.cold_start_paper_risk if self.settings.execution_mode is ExecutionMode.PAPER else None
        return size_position(p_cal=p_cal, b=b, stop_frac=stop_frac, cost_frac=cost, equity=portfolio.equity,
                             price=entry_px, lot_size=inst.lot_size, min_notional=inst.min_notional,
                             gross_used=portfolio.gross_notional, eff=effective_limits(self.limits, self.dd.tier),
                             edge_buffer=self.limits.edge_buffer, cold_start_paper_risk=cold)

    def _liquidation_ok(self, sizing: SizingResult, stop_frac: float, equity: float) -> bool:
        if self.costs.profile.venue_kind == "spot":
            return True                                    # no leverage, no liquidation
        lev = sizing.notional / equity if equity > 0 else float("inf")
        if lev > self.limits.max_leverage:
            return False
        return stop_frac * self.limits.liquidation_buffer_mult < 1.0 / max(lev, 1e-12)

    # ------------------------------------------------------------------ public
    def authorize(self, decision: ReflexDecision, env: SnapshotEnvelope, portfolio: PortfolioView,
                  book: BookSnapshot, mode: Mode, *, depth: BookSnapshot | None = None,
                  envelope_valid: bool = True) -> Authorization | GateResult:
        now = self.clock.now()
        side = decision.direction
        entry_px = (book.best_ask if side is not Direction.SHORT else book.best_bid) or 0.0
        if side is not Direction.FLAT and entry_px > 0:
            br = compute_bracket(side, entry_px, float(env.model_snapshot.vol.atr_bp), self.strategy)
            sizing = self._sizing(decision, env, portfolio, entry_px, br.stop_frac, br.tp_frac)
        else:
            br = None
            sizing = SizingResult(0.0, 0.0, 0.0, ReasonCode.G12_SIZE_BELOW_MIN)
        sp = spread_bp(book)
        open_positions = len(portfolio.positions)
        ctx = GateContext(
            decision=decision, envelope_valid=envelope_valid and entry_px > 0, mode=mode,
            kill_switch_tripped=self.kill_switch.is_tripped(), strategy=self.strategy, limits=self.limits,
            dd_tier=self.dd.tier, daily_halted=self.daily.halted_until() is not None,
            code_risk_state=code_risk_state(self.dd.tier, self.daily.loss_frac(), self.degraded, limits=self.limits),
            position_open=(portfolio.position(env.symbol) is not None
                           or open_positions >= self.limits.max_concurrent_positions),
            cooldown_active=self.cooldowns.blocked(env.symbol, now), entries_today=self.entries_today(now),
            sizing=sizing, spread_bp=sp if sp is not None else float("inf"),
            depth_l5_notional=depth_notional(depth or book, 5),
            liquidation_buffer_ok=br is None or self._liquidation_ok(sizing, br.stop_frac, portfolio.equity),
            allowed_sources=self.allowed_sources,
        )
        result = evaluate_gates(ctx)
        if not result.passed:
            return result
        assert br is not None
        auth = _issue(decision_id=decision.decision_id, symbol=env.symbol, side=side, qty=sizing.qty,
                      notional=sizing.notional, entry_ref_px=entry_px, stop_px=br.stop_px, tp_px=br.tp_px,
                      time_stop_ts=env.as_of_ts + timedelta(seconds=self.strategy.horizon_bars * DECISION_INTERVAL_S),
                      risk_frac=sizing.risk_frac, issued_ts=now)
        day = self._day(now)
        self._entries[day] = self._entries.get(day, 0) + 1
        return auth

    def on_tick(self, portfolio: PortfolioView, now: datetime) -> list[RiskAction]:
        prev_tier: DrawdownTier = self.dd.tier
        was_halted = self.daily.halted_until() is not None
        new_tier = self.dd.update(portfolio.equity)
        halted = self.daily.update(portfolio.equity, now)
        return ladder_actions(prev_tier, new_tier, halted and not was_halted)
