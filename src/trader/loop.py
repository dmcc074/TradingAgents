"""The decision pipeline shared by the offline replay and the live paper trader (02 §3.2–3.3).

Per 5 m bar close T and symbol: features(T) → causal snapshot → wake-up filter → Reflex (never raises) →
RiskEngine (gates, code-owned bracket, sizing) → OrderManager (entry → stop → TP) → paper fills → portfolio →
L8 ladder. Every artefact is journaled. Shadow labels (bracket outcomes of every directional decision, resolved
only from bars that have already closed) feed the nightly Brier/calibration review.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Sequence

from specs.schemas import (
    DECISION_INTERVAL_S,
    Direction,
    EscalationEvent,
    GateResult,
    Mode,
    PositionSide,
    ReasonCode,
    RawEvent,
    ReflexDecision,
    Severity,
    SnapshotEnvelope,
    StrategyConfig,
    estimate_state_tokens,
)
from src.backtest.bracket_labeler import label_bracket
from src.common.clock import Clock
from src.common.errors import CausalityViolation, SnapshotInvalid
from src.common.journal import Journal
from src.common.metrics import Metrics
from src.execution.mode import ModeController
from src.execution.order_manager import OrderManager
from src.execution.paper import PaperExchange
from src.execution.portfolio import Portfolio
from src.reflex.protocol import ReflexClient
from src.risk.authorization import Authorization
from src.risk.brackets import compute_bracket
from src.risk.circuit_breakers import EnterMode, Escalate, FlattenAll, RiskAction, TripKillSwitch
from src.risk.engine import RiskEngine
from src.risk.kill_switch import KillSwitch
from src.state.bars import BarBuilder
from src.state.causal import CausalGuard
from src.state.features import FeatureConfig, FeatureEngine
from src.state.parse import book_from, ctx_from, trades_from
from src.state.snapshot import SnapshotBuilder
from src.state.types import Bar, PositionView
from src.state.wakeup import WakeContext, WakeupFilter

log = logging.getLogger("ta.trader")
_RUNNING = (Mode.PAPER_RUNNING, Mode.LIVE_RUNNING)


@dataclass(frozen=True)
class SnapshotSummary:
    snapshot_id: str
    symbol: str
    as_of_ts: datetime
    state_tokens_est: int
    wake: bool


@dataclass
class TradeRecord:
    decision_id: object
    symbol: str
    side: Direction
    decision_as_of_ts: datetime
    entry_ts: datetime
    entry_px: float
    qty: float
    stop_px: float
    tp_px: float
    time_stop_ts: datetime
    exit_ts: datetime | None = None
    exit_px: float | None = None
    pnl: float | None = None


@dataclass
class _Pending:
    decision: ReflexDecision
    entry_px: float
    stop_frac: float
    tp_frac: float
    cost_frac: float


@dataclass
class _Sym:
    fe: FeatureEngine
    bars5: BarBuilder
    bars1: BarBuilder
    last_call: datetime | None = None
    last_rv_ratio: float | None = None
    data_gaps: int = 0
    pending: list[_Pending] = field(default_factory=list)


class DecisionPipeline:
    def __init__(self, *, symbols: Sequence[str], reflex: ReflexClient, risk: RiskEngine, orders: OrderManager,
                 exchange: PaperExchange, portfolio: Portfolio, journal: Journal, mode: ModeController,
                 clock: Clock, wakeup: WakeupFilter, strategy: StrategyConfig, kill_switch: KillSwitch,
                 metrics: Metrics | None = None, feature_cfg: FeatureConfig | None = None,
                 guard: CausalGuard | None = None, persist_state: bool = False) -> None:
        self.reflex, self.risk, self.orders, self.exchange = reflex, risk, orders, exchange
        self.portfolio, self.journal, self.mode, self.clock = portfolio, journal, mode, clock
        self.wakeup, self.strategy, self.kill_switch = wakeup, strategy, kill_switch
        self.metrics = metrics or Metrics()
        self.builder = SnapshotBuilder(guard or CausalGuard(), clock)
        self.syms: dict[str, _Sym] = {}
        for s in symbols:
            fe = FeatureEngine(s, feature_cfg)
            self.syms[s] = _Sym(fe, BarBuilder(s, 300, big_print_size=fe.big_print_threshold), BarBuilder(s, 60))
        self.snapshots: list[SnapshotSummary] = []
        self.trades: list[TradeRecord] = []
        self.open_trades: dict[str, TradeRecord] = {}
        self.causality_violations = 0
        self.invalid_snapshots = 0
        self._consecutive_fallbacks = 0
        # Why the process is DEGRADED. Each cause clears independently; the mode returns to running only when
        # none remains. "reflex" clears on a healthy Reflex answer; "preflight" and "unprotected" are sticky
        # (restart / operator review).
        self.degraded_reasons: set[str] = set()
        # Restart state (02 §7.1): saved after fills, ladder changes and every bar close (off in offline replay).
        self.persist_state = persist_state
        # Serialises everything that reads the portfolio to size or changes positions: authorize → execute → fill
        # sync, ladder/kill-switch flattens and time stops. Without it, two symbols deciding concurrently (feed loop
        # + heartbeat) size against a portfolio missing the other's fill and breach the gross cap once the adapter
        # yields (any network adapter). Reflex calls stay OUTSIDE the lock, so risk ticks never wait on Jev.
        self._order_lock = asyncio.Lock()
        self._last_persist: datetime | None = None

    def persist(self) -> None:
        if not self.persist_state:
            return
        from src.trader.state_store import capture

        self.journal.save_state(self.clock.now(), capture(self))
        self._last_persist = self.clock.now()

    # ------------------------------------------------------------------ DEGRADED bookkeeping
    def degrade(self, key: str, detail: str) -> None:
        self.degraded_reasons.add(key)
        if self.mode.mode in _RUNNING:
            self.mode.try_transition(Mode.DEGRADED, f"{key}: {detail}")

    def clear_degraded(self, key: str, detail: str) -> None:
        self.degraded_reasons.discard(key)
        if self.mode.mode is Mode.DEGRADED and not self.degraded_reasons:
            self.mode.try_transition(self.mode.running_mode, detail)

    def resume(self, detail: str) -> None:
        """Leave a pause (e.g. PAUSED_DAILY); land in DEGRADED, not running, if a degrade cause remains."""
        if self.mode.try_transition(self.mode.running_mode, detail) and self.degraded_reasons:
            self.mode.try_transition(Mode.DEGRADED, "still degraded: " + ", ".join(sorted(self.degraded_reasons)))

    # ------------------------------------------------------------------ events
    async def on_event(self, ev: RawEvent) -> None:
        st = self.syms.get(ev.symbol)
        if st is None:
            return
        if ev.channel == "trades":
            for t in trades_from(ev):
                st.fe.on_trade(t)
                for b in st.bars1.on_trade(t):
                    st.fe.on_bar(b)
                closed5 = st.bars5.on_trade(t)
                self.exchange.on_trade(t)
                for b in closed5:
                    await self._on_bar5(ev.symbol, b)
        elif ev.channel == "bbo":
            snap = book_from(ev)
            st.fe.on_bbo(snap)
            self.exchange.on_book(snap)
        elif ev.channel == "l2Book":
            snap = book_from(ev)
            st.fe.on_book(snap)
            self.exchange.on_book(snap)
        elif ev.channel == "assetCtx":
            st.fe.on_ctx(ctx_from(ev))
        elif ev.channel == "gap":
            st.data_gaps += 1
            self.metrics.incr("feed.gap", symbol=ev.symbol)
        await self._sync_fills()
        if self.portfolio.view().positions:
            await self._risk_tick()
        await self.on_clock(self.clock.now())

    async def on_clock(self, now: datetime) -> None:
        for sym, st in self.syms.items():
            for b in st.bars1.on_clock(now):
                st.fe.on_bar(b)
            for b in st.bars5.on_clock(now):
                await self._on_bar5(sym, b)

    async def _on_bar5(self, symbol: str, bar: Bar) -> None:
        self.syms[symbol].fe.on_bar(bar)
        await self.on_bar_close(symbol, bar.close_ts)

    # ------------------------------------------------------------------ fills, marks, ladder
    def _marks(self) -> dict[str, float]:
        out = {}
        for sym, st in self.syms.items():
            top = st.fe.top.latest()
            if top is not None and top.mid:
                out[sym] = top.mid
        return out

    async def _sync_fills(self) -> None:
        fills = self.exchange.drain_fills()
        for fill in fills:
            self.journal.write(fill)
            closed = self.portfolio.apply_fill(fill)
            if closed is None:
                continue
            tr = self.open_trades.get(closed.symbol)
            if tr is not None and self.portfolio.view().position(closed.symbol) is None:
                tr.exit_ts, tr.exit_px = fill.ts, fill.price
                tr.pnl = (tr.pnl or 0.0) + closed.pnl
                self.trades.append(tr)
                del self.open_trades[closed.symbol]
                self.risk.cooldowns.on_trade_closed(closed.symbol, tr.pnl, fill.ts)
            elif tr is not None:
                tr.pnl = (tr.pnl or 0.0) + closed.pnl
        if fills:
            self.persist()

    async def _risk_tick(self) -> None:
        now = self.clock.now()
        self.portfolio.mark(self._marks(), now)
        view = self.portfolio.view()
        prev = self.risk.dd.tier
        prev_hwm, prev_halt = self.risk.dd.hwm, self.risk.daily.halted_until()
        actions = self.risk.on_tick(view, now)
        if self.risk.dd.tier is not prev:
            self.journal.record_ladder_event(now, prev.value, self.risk.dd.tier.value, view.equity, self.risk.dd.hwm,
                                             self.risk.daily.day_start_equity)
        await self._apply(actions)
        await self.check_kill_switch()
        if (self.risk.dd.tier is not prev or self.risk.daily.halted_until() != prev_halt
                or (self.risk.dd.hwm != prev_hwm
                    and (self._last_persist is None or (now - self._last_persist).total_seconds() >= 5))):
            self.persist()                                   # ladder changes at once; HWM-only at most every 5 s
        if self.mode.mode is Mode.PAUSED_DAILY and self.risk.daily.halted_until() is None:
            self.resume("daily loss pause released at 00:00 UTC")

    async def check_kill_switch(self) -> None:
        """Flatten + HALTED once the kill-switch file exists. Called on every risk tick AND by the 1 s heartbeat,
        so a flat trader also halts within about a second (not only at the next bar close)."""
        if self.kill_switch.is_tripped() and self.mode.mode is not Mode.HALTED:
            async with self._order_lock:
                await self.orders.flatten_all("kill switch tripped")
                await self._sync_fills()
            self.mode.try_transition(Mode.HALTED, "kill switch tripped")
            self.persist()

    async def _apply(self, actions: Sequence[RiskAction]) -> None:
        for a in actions:
            if isinstance(a, FlattenAll):
                async with self._order_lock:
                    await self.orders.flatten_all(a.reason)
                    await self._sync_fills()
            elif isinstance(a, TripKillSwitch):
                self.kill_switch.trip(a.reason)
            elif isinstance(a, EnterMode):
                if not self.mode.try_transition(a.mode, a.reason):
                    log.warning("mode transition to %s refused from %s", a.mode, self.mode.mode)
            elif isinstance(a, Escalate):
                self._escalate(a.kind, a.severity, None, None, a.kind)

    def _escalate(self, kind: str, severity: Severity, symbol: str | None, decision_id: object, detail: str) -> None:
        self.journal.write(EscalationEvent(kind=kind, severity=severity, symbol=symbol, decision_id=decision_id,
                                           ts=self.clock.now(), detail=detail,
                                           dedupe_key=f"{kind}:{symbol or '*'}"))  # type: ignore[arg-type]

    # ------------------------------------------------------------------ decision at bar close
    def _position_view(self, symbol: str, bars_since: int) -> PositionView:
        view = self.portfolio.view()
        pos = view.position(symbol)
        if pos is None:
            return PositionView("flat", 0.0, 0)
        mark = view.marks.get(symbol, pos.entry_px)
        tr = self.open_trades.get(symbol)
        risk_unit = abs(pos.entry_px - tr.stop_px) if tr else 0.0
        upnl = (mark - pos.entry_px) * (1 if pos.side is PositionSide.LONG else -1)
        return PositionView(pos.side.value, upnl / risk_unit if risk_unit > 0 else 0.0, bars_since)  # type: ignore[arg-type]

    async def _time_stops(self, symbol: str, now: datetime) -> None:
        tr = self.open_trades.get(symbol)
        pos = self.portfolio.view().position(symbol)
        if tr is not None and pos is not None and now >= tr.time_stop_ts:
            async with self._order_lock:
                pos = self.portfolio.view().position(symbol)            # re-read under the lock
                if pos is not None:
                    await self.orders.exit_position(pos, "time stop", tag="timestop")
                    await self._sync_fills()

    def _resolve_labels(self, symbol: str) -> None:
        st = self.syms[symbol]
        keep = []
        for p in st.pending:
            future = [b for b in st.fe.bars5 if b.open_ts >= p.decision.as_of_ts]
            out = label_bracket(side=p.decision.direction, entry_px=p.entry_px, stop_frac=p.stop_frac,
                                tp_frac=p.tp_frac, horizon_bars=self.strategy.horizon_bars, future_bars=future,
                                cost_frac=p.cost_frac)
            if out.label is None:
                keep.append(p)
                continue
            d = p.decision
            self.journal.record_outcome(decision_id=d.decision_id, symbol=d.symbol, as_of_ts=d.as_of_ts,
                                        side=d.direction.value, p_dir=d.raw.direction_probs[d.direction],  # type: ignore[union-attr]
                                        regime=d.regime.value, label=out.label, r_multiple=out.r_multiple or 0.0,
                                        origin=f"shadow:{d.source}")
        st.pending = keep

    def _queue_label(self, d: ReflexDecision, env: SnapshotEnvelope) -> None:
        if d.raw is None or d.direction is Direction.FLAT:
            return
        top = self.syms[d.symbol].fe.top.as_of(env.as_of_ts)
        px = (top.best_ask if d.direction is Direction.LONG else top.best_bid) if top else None
        if not px:
            return
        br = compute_bracket(d.direction, px, float(env.model_snapshot.vol.atr_bp), self.strategy)
        cost = self.risk.costs.round_trip_cost_frac(funding_8h_bp=env.model_snapshot.deriv.fund_8h_bp,
                                                    horizon_s=self.strategy.horizon_bars * DECISION_INTERVAL_S,
                                                    side=d.direction)
        self.syms[d.symbol].pending.append(_Pending(d, px, br.stop_frac, br.tp_frac, cost))

    async def on_bar_close(self, symbol: str, as_of: datetime) -> None:
        try:
            await self._on_bar_close(symbol, as_of)
        finally:
            self.persist()                                   # entries, cooldowns, open trades, sticky DEGRADED

    async def _on_bar_close(self, symbol: str, as_of: datetime) -> None:
        st = self.syms[symbol]
        now = self.clock.now()
        self._resolve_labels(symbol)
        await self._sync_fills()
        await self._risk_tick()
        await self._time_stops(symbol, now)
        tr = self.open_trades.get(symbol)
        bars_held = int((as_of - tr.entry_ts).total_seconds() // DECISION_INTERVAL_S) if tr else 0
        try:
            fs = st.fe.compute(as_of, self._position_view(symbol, max(bars_held, 0)))
            env = self.builder.build(fs, data_gaps=st.data_gaps)
        except CausalityViolation as exc:
            self.causality_violations += 1
            self._escalate("risk_danger", Severity.CRITICAL, symbol, None, f"causality violation: {exc}")
            return
        except SnapshotInvalid as exc:
            self.invalid_snapshots += 1
            self.metrics.incr("snapshot.invalid", symbol=symbol)
            log.debug("snapshot invalid at %s %s: %s", symbol, as_of, exc)
            return
        self.journal.write(env)
        minutes = None if st.last_call is None else (as_of - st.last_call).total_seconds() / 60
        wctx = WakeContext(mode=self.mode.mode, in_position=tr is not None,
                           cooldown_active=self.risk.cooldowns.blocked(symbol, now), minutes_since_last_call=minutes,
                           last_rv_ratio=st.last_rv_ratio, r5m_sigma_bp=st.fe.r5m_sigma_bp(as_of),
                           reflex_probe=self.mode.mode is Mode.DEGRADED and self.degraded_reasons == {"reflex"})
        wake = self.wakeup.should_wake(env, wctx)
        self.journal.record_wake(symbol, as_of, wake.wake, wake.triggers)
        self.snapshots.append(SnapshotSummary(env.snapshot_id, symbol, as_of,
                                              estimate_state_tokens(len(env.serialized)), wake.wake))
        if not wake.wake or await self.journal.has_decision(symbol, as_of):
            return
        st.last_call, st.last_rv_ratio = as_of, env.model_snapshot.vol.rv_ratio
        decision = await self.reflex.decide(env)
        self.journal.write(decision)
        self._queue_label(decision, env)
        await self._handle_decision(decision, env)

    async def _handle_decision(self, decision: ReflexDecision, env: SnapshotEnvelope) -> None:
        symbol = env.symbol
        if decision.source == "fallback":
            self._consecutive_fallbacks += 1
            self._escalate("fallback", Severity.WARN, symbol, decision.decision_id,
                           decision.fallback_reason.value if decision.fallback_reason else "fallback")
            if self._consecutive_fallbacks >= 3:
                self.degrade("reflex", "≥ 3 consecutive Reflex fallbacks")
        else:
            self._consecutive_fallbacks = 0
            if "reflex" in self.degraded_reasons:
                self.clear_degraded("reflex", "Reflex healthy again")
        async with self._order_lock:
            await self._authorize_and_execute(decision, env)

    async def _authorize_and_execute(self, decision: ReflexDecision, env: SnapshotEnvelope) -> None:
        symbol = env.symbol
        st = self.syms[symbol]
        book = self.exchange.top(symbol) or st.fe.top.latest()
        if book is None:
            self.journal.write(GateResult(decision_id=decision.decision_id, passed=False,
                                          reason=ReasonCode.G1_SNAPSHOT_INVALID, detail="no book"))
            return
        try:
            out = self.risk.authorize(decision, env, self.portfolio.view(), book, self.mode.mode,
                                      depth=st.fe.depth.as_of(env.as_of_ts))
        except Exception as exc:  # noqa: BLE001 - risk layer failure → HALTED (fail closed, 02 §7)
            log.exception("risk engine failure → HALTED")
            self._escalate("risk_danger", Severity.CRITICAL, symbol, decision.decision_id, repr(exc))
            await self.orders.flatten_all("risk engine failure")
            self.mode.try_transition(Mode.HALTED, f"risk engine failure: {exc!r}")
            return
        if isinstance(out, GateResult):
            self.journal.write(out)
            if out.escalate:
                kind = "low_confidence" if out.reason is ReasonCode.G3_ESCALATE_LOW_CONFIDENCE else "crisis"
                self._escalate(kind, Severity.WARN, symbol, decision.decision_id, out.detail or out.reason.value)
            return
        self.journal.write(GateResult(decision_id=decision.decision_id, passed=True, reason=ReasonCode.PASSED))
        await self._execute(out, decision)

    async def _execute(self, auth: Authorization, decision: ReflexDecision) -> None:
        report = await self.orders.execute(auth)
        if report.entry_filled:
            # registered BEFORE the fills are synced, so an instantly filled stop/flatten closes this record
            self.open_trades[auth.symbol] = TradeRecord(
                decision_id=auth.decision_id, symbol=auth.symbol, side=auth.side,
                decision_as_of_ts=decision.as_of_ts, entry_ts=self.clock.now(), entry_px=report.avg_px or 0.0,
                qty=report.filled_qty, stop_px=auth.stop_px, tp_px=auth.tp_px, time_stop_ts=auth.time_stop_ts)
        await self._sync_fills()
        if report.entry_filled and self.portfolio.view().position(auth.symbol) is not None:
            self.portfolio.set_bracket(auth.symbol, auth.stop_px, auth.tp_px)
            self.persist()                                   # the fill was saved before the bracket was recorded
        if report.entry_filled and not report.flattened and not (report.stop_ok and report.tp_ok):
            # L7 violated and the flatten failed: no new entries until an operator has looked (02 §7).
            self._escalate("risk_danger", Severity.CRITICAL, auth.symbol, auth.decision_id,
                           f"position without both protective orders: {report.detail}")
            self.degrade("unprotected", f"{auth.symbol} {report.detail}")
            self.persist()

