"""Phase 5 adversarial-audit regressions (each test fails on the Gate 4 build).

1. DEGRADED deadlock: DEGRADED suppressed every wake-up, so the Reflex-recovery path could never run; and a
   preflight-caused DEGRADED would have been cleared by an unrelated healthy Reflex answer.
2. Take-profit failure cancelled the stop BEFORE flattening: a failed flatten left the position naked.
3. An entry left without both protective orders (and not flattened) must stop new entries (sticky DEGRADED).
4. L8 equity must be the liquidation value (mark − exit fee − slippage), not the mid.
5. Perp funding cost must be side-aware; unknown side → conservative |funding|.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from specs.schemas import CostScenario, Direction, ExecutionMode, FillRecord, Mode, StrategyConfig, WakeupConfig
from tests.conftest import T0, TYPICAL_SNAPSHOT, decision_id, impl, make_envelope, snapshot_from
from tests.unit.risk.test_sl_tp_mandatory import FakeAdapter, _auth, _manager


# ----------------------------------------------------------------------------- 1. DEGRADED reasons + probe
def _pipeline(**over: Any):
    loop, mode_mod, clock_mod = impl("src.trader.loop"), impl("src.execution.mode"), impl("src.common.clock")
    clock = clock_mod.ReplayClock(T0)
    mode = mode_mod.ModeController(ExecutionMode.PAPER, None, clock)
    mode.transition(Mode.PREFLIGHT, "test")
    mode.transition(Mode.PAPER_RUNNING, "test")
    kw: dict[str, Any] = dict(symbols=[], reflex=None, risk=None, orders=None, exchange=None, portfolio=None,
                              journal=_NullJournal(), mode=mode, clock=clock, wakeup=None, strategy=StrategyConfig(),
                              kill_switch=None)
    kw.update(over)
    return loop.DecisionPipeline(**kw)


class _NullJournal:
    def __init__(self) -> None:
        self.written: list[Any] = []

    def write(self, rec: Any) -> None:
        self.written.append(rec)


def test_reflex_recovery_does_not_clear_a_preflight_degrade() -> None:
    p = _pipeline()
    p.degrade("preflight", "clock_skew")
    p.degrade("reflex", "3 fallbacks")
    p.clear_degraded("reflex", "Reflex healthy again")
    assert p.mode.mode is Mode.DEGRADED and p.degraded_reasons == {"preflight"}


def test_reflex_recovery_resumes_running_when_it_was_the_only_reason() -> None:
    p = _pipeline()
    p.degrade("reflex", "3 fallbacks")
    assert p.mode.mode is Mode.DEGRADED
    p.clear_degraded("reflex", "Reflex healthy again")
    assert p.mode.mode is Mode.PAPER_RUNNING and not p.degraded_reasons


def test_leaving_daily_pause_returns_to_degraded_when_a_reason_remains() -> None:
    p = _pipeline()
    p.degrade("preflight", "clock_skew")
    p.mode.transition(Mode.PAUSED_DAILY, "daily loss")
    p.resume("daily loss pause released")
    assert p.mode.mode is Mode.DEGRADED


def _env(**patch: dict):
    d = json.loads(json.dumps(TYPICAL_SNAPSHOT))
    for block, values in patch.items():
        d[block].update(values)
    return make_envelope(snapshot_from(d))


def _wctx(**kw: Any):
    w = impl("src.state.wakeup")
    base = dict(mode=Mode.DEGRADED, in_position=False, cooldown_active=False, minutes_since_last_call=61.0,
                last_rv_ratio=0.84, r5m_sigma_bp=20.0)
    base.update(kw)
    return w.WakeContext(**base)


def test_degraded_by_reflex_probes_on_heartbeat_only() -> None:
    f = impl("src.state.wakeup").WakeupFilter(WakeupConfig())
    assert f.should_wake(_env(), _wctx(reflex_probe=True)).wake                       # heartbeat due → probe
    assert not f.should_wake(_env(px={"r_5m_bp": -80}), _wctx(reflex_probe=True,      # shock alone: no probe
                                                              minutes_since_last_call=5.0)).wake
    assert not f.should_wake(_env(), _wctx(reflex_probe=False)).wake                  # other DEGRADED: silent


# ----------------------------------------------------------------------------- 2. TP failure ordering
@dataclass
class RecordingAdapter(FakeAdapter):
    events: list[str] = field(default_factory=list)

    async def submit(self, order: Any) -> Any:
        self.events.append(f"submit:{order.leg}")
        return await super().submit(order)

    async def cancel(self, client_order_id: str) -> None:
        self.events.append(f"cancel:{client_order_id.rsplit('-', 1)[-1]}")


async def test_tp_failure_keeps_the_stop_when_flatten_fails(tmp_path: Path) -> None:
    adapter = RecordingAdapter(reject_legs={"tp", "exit"})
    report = await (await _manager(adapter, tmp_path)).execute(_auth())
    assert not any(e.startswith("cancel:") for e in adapter.events), adapter.events
    assert report.entry_filled and report.stop_ok and not report.tp_ok and not report.flattened


async def test_tp_failure_flattens_before_cancelling_the_stop(tmp_path: Path) -> None:
    adapter = RecordingAdapter(reject_legs={"tp"})
    report = await (await _manager(adapter, tmp_path)).execute(_auth())
    assert report.flattened
    assert adapter.events.index("submit:exit") < next(i for i, e in enumerate(adapter.events) if e.startswith("cancel:"))


# ----------------------------------------------------------------------------- 3. unprotected entry → DEGRADED
@dataclass
class _StubOrders:
    report: Any

    async def execute(self, auth: Any) -> Any:
        return self.report


class _StubExchange:
    def drain_fills(self) -> list:
        return []


@pytest.mark.parametrize(("stop_ok", "tp_ok"), [(False, False), (True, False)])
async def test_unprotected_entry_degrades_and_blocks_new_entries(stop_ok: bool, tp_ok: bool) -> None:
    om = impl("src.execution.order_manager")
    auth = _auth()
    rep = om.ExecutionReport(auth.decision_id, True, 1.0, 100.0, stop_ok, tp_ok, False, "flatten failed")
    p = _pipeline(orders=_StubOrders(rep), exchange=_StubExchange(),
                  portfolio=impl("src.execution.portfolio").Portfolio(10_000.0))
    dec = type("D", (), {"as_of_ts": T0})()
    await p._execute(auth, dec)
    assert p.mode.mode is Mode.DEGRADED and "unprotected" in p.degraded_reasons
    p.clear_degraded("reflex", "Reflex healthy again")
    assert p.mode.mode is Mode.DEGRADED                                  # sticky: operator review


# ----------------------------------------------------------------------------- 4. liquidation-value equity
def _profile(**over: Any) -> CostScenario:
    base = dict(name="uk_spot_market", venue_kind="spot", maker_bp=40, taker_bp=80, entry_liquidity="taker",
                slippage_bp=1.0, source_url="https://www.kraken.com/pro/fees", retrieved="2026-12-05")
    base.update(over)
    return CostScenario(**base)


def test_equity_is_marked_at_liquidation_value() -> None:
    cm = impl("src.execution.costs").CostModel(_profile())
    assert cm.exit_cost_frac == pytest.approx((80 + 1) / 1e4)
    p = impl("src.execution.portfolio").Portfolio(10_000.0, exit_cost_frac=cm.exit_cost_frac)
    p.apply_fill(FillRecord(fill_id="1", client_order_id="a", symbol="BTC", side="buy", qty=1.0, price=100.0,
                            fee=0.8, liquidity="taker", ts=T0))
    p.mark({"BTC": 100.0})
    assert p.view().equity == pytest.approx(10_000.0 - 100.0 - 0.8 + 100.0 * (1 - 0.0081))


# ----------------------------------------------------------------------------- 5. side-aware funding
def test_funding_cost_is_side_aware_and_conservative_when_side_unknown() -> None:
    cm = impl("src.execution.costs").CostModel(_profile(name="perps", venue_kind="perp", maker_bp=2, taker_bp=5))
    base = (5 + 5 + 2) / 1e4
    assert cm.round_trip_cost_frac(funding_8h_bp=-8.0, horizon_s=3600, side=Direction.SHORT) == pytest.approx(base + 1e-4)
    assert cm.round_trip_cost_frac(funding_8h_bp=8.0, horizon_s=3600, side=Direction.SHORT) == pytest.approx(base)
    assert cm.round_trip_cost_frac(funding_8h_bp=-8.0, horizon_s=3600, side=Direction.LONG) == pytest.approx(base)
    assert cm.round_trip_cost_frac(funding_8h_bp=-8.0, horizon_s=3600) == pytest.approx(base + 1e-4)


# ----------------------------------------------------------------------------- 6. code risk state reads RiskLimits
def test_code_risk_state_caution_threshold_comes_from_limits() -> None:
    from specs.schemas import DrawdownTier, RiskLimits, RiskState
    cb = impl("src.risk.circuit_breakers")
    assert cb.code_risk_state(DrawdownTier.NONE, 0.016, False, limits=RiskLimits()) is RiskState.SAFE
    tight = RiskLimits(caution_daily_loss=0.015)
    assert cb.code_risk_state(DrawdownTier.NONE, 0.016, False, limits=tight) is RiskState.CAUTION


def test_code_risk_state_danger_matches_the_daily_monitor_boundary() -> None:
    from specs.schemas import DrawdownTier, RiskLimits, RiskState
    cb = impl("src.risk.circuit_breakers")
    lim = RiskLimits()
    just_under = lim.daily_loss_limit * (1 - 1e-12)                 # the monitor already counts this as breached
    assert cb.code_risk_state(DrawdownTier.NONE, just_under, False, limits=lim) is RiskState.DANGER


def test_caution_must_sit_below_the_daily_loss_limit() -> None:
    from pydantic import ValidationError

    from specs.schemas import RiskLimits
    with pytest.raises(ValidationError):
        RiskLimits(caution_daily_loss=0.03)


def test_engine_uses_its_own_limits_for_code_risk_state(tmp_path: Path) -> None:
    from datetime import timedelta

    from specs.schemas import CostScenario, Mode, ReasonCode, RiskLimits
    from tests.conftest import make_decision, make_envelope
    cfg, cb, eng = impl("src.common.config"), impl("src.risk.circuit_breakers"), impl("src.risk.engine")
    cal, ks, costs, clock = (impl("src.risk.calibration"), impl("src.risk.kill_switch"), impl("src.execution.costs"),
                             impl("src.common.clock"))
    t = impl("src.state.types")
    lim = RiskLimits(caution_daily_loss=0.005)
    prof = CostScenario(name="perps", venue_kind="perp", maker_bp=2, taker_bp=5, entry_liquidity="taker",
                        source_url="https://www.kraken.com/pro/fees", retrieved="2026-12-05")
    now = T0 + timedelta(seconds=1)
    daily = cb.DailyLossMonitor(lim)
    daily.update(10_000.0, now)
    daily.update(9_900.0, now)                                       # 1 % daily loss: ≥ 0.5 % caution
    engine = eng.RiskEngine(lim, StrategyConfig(), cfg.load_settings({}, tmp_path), cal.Calibrator(None),
                            ks.KillSwitch(tmp_path / "KS"), costs.CostModel(prof), cb.DrawdownMonitor(lim, 10_000.0),
                            daily, cb.CooldownTracker(lim), clock.ReplayClock(now))
    book = t.BookSnapshot("BTC", T0, T0, (t.BookLevel(99.99, 500.0),), (t.BookLevel(100.01, 500.0),))
    out = engine.authorize(make_decision(), make_envelope(),
                           impl("src.execution.portfolio").Portfolio(10_000.0).view(), book, Mode.PAPER_RUNNING)
    assert out.reason is ReasonCode.G8_RISK_STATE_CODE


# ----------------------------------------------------------------------------- 7. cold start needs a positive net payoff
def _cold(stop: float, tp: float, cost: float):
    from specs.schemas import DrawdownTier, RiskLimits
    k, lim = impl("src.risk.kelly"), impl("src.risk.limits")
    return k.size_position(p_cal=None, b=k.payoff_ratio(stop, tp, cost), stop_frac=stop, cost_frac=cost,
                           equity=10_000.0, price=100.0, lot_size=0.001, min_notional=10.0, gross_used=0.0,
                           eff=lim.effective_limits(RiskLimits(), DrawdownTier.NONE), edge_buffer=0.03,
                           cold_start_paper_risk=0.001)


def test_cold_start_refuses_a_take_profit_that_cannot_cover_costs() -> None:
    from specs.schemas import ReasonCode
    # uk_spot_market: 160 bp round trip; ATR-based stop 42 bp → TP 84 bp nets −76 bp even when it is HIT
    assert _cold(0.0042, 0.0084, 0.0162).reject is ReasonCode.G11_NO_EDGE
    assert _cold(0.0080, 0.0160, 0.0162).reject is ReasonCode.G11_NO_EDGE        # TP − cost < 0 still
    assert _cold(0.0100, 0.0200, 0.0162).reject is None                          # TP nets +38 bp → may trade
