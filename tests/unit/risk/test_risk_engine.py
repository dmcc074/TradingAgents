"""RiskEngine integration: gates + bracket + sizing → Authorization, and ladder actions from on_tick."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from specs.schemas import CostScenario, Direction, DrawdownTier, Mode, ReasonCode, RiskLimits, StrategyConfig
from tests.conftest import T0, impl, make_decision, make_envelope, make_fallback


def _engine(tmp_path: Path, *, mode: str = "paper", allowed=frozenset({"jev"})):
    cfg, cb = impl("src.common.config"), impl("src.risk.circuit_breakers")
    eng, cal, ks = impl("src.risk.engine"), impl("src.risk.calibration"), impl("src.risk.kill_switch")
    costs, clock = impl("src.execution.costs"), impl("src.common.clock")
    settings = cfg.load_settings({"EXECUTION_MODE": mode}, tmp_path)
    lim = RiskLimits()
    prof = CostScenario(name="perps", venue_kind="perp", maker_bp=2, taker_bp=5, entry_liquidity="taker",
                        source_url="https://www.kraken.com/pro/fees", retrieved="2026-12-05")
    return eng.RiskEngine(lim, StrategyConfig(), settings, cal.Calibrator(None), ks.KillSwitch(tmp_path / "KS"),
                          costs.CostModel(prof), cb.DrawdownMonitor(lim, 10_000.0), cb.DailyLossMonitor(lim),
                          cb.CooldownTracker(lim), clock.ReplayClock(T0 + timedelta(seconds=1)),
                          allowed_sources=allowed)


def _book():
    t = impl("src.state.types")
    return t.BookSnapshot("BTC", T0, T0, (t.BookLevel(99.99, 500.0),), (t.BookLevel(100.01, 500.0),))


def _flat_portfolio():
    return impl("src.execution.portfolio").Portfolio(10_000.0).view()


def test_clean_long_is_authorized_with_code_computed_bracket(tmp_path: Path) -> None:
    out = _engine(tmp_path).authorize(make_decision(), make_envelope(), _flat_portfolio(), _book(),
                                      Mode.PAPER_RUNNING)
    auth = impl("src.risk.authorization")
    assert isinstance(out, auth.Authorization)
    assert out.side is Direction.LONG and out.stop_px < out.entry_ref_px < out.tp_px
    assert out.risk_frac == pytest.approx(RiskLimits().cold_start_paper_risk)     # cold start, paper
    assert out.time_stop_ts == T0 + timedelta(hours=1)


def test_live_cold_start_is_refused_by_g11(tmp_path: Path) -> None:
    eng = _engine(tmp_path, mode="live")
    out = eng.authorize(make_decision(), make_envelope(), _flat_portfolio(), _book(), Mode.LIVE_RUNNING)
    assert out.reason is ReasonCode.G11_NOT_CALIBRATED


def test_fallback_never_trades(tmp_path: Path) -> None:
    out = _engine(tmp_path).authorize(make_fallback(), make_envelope(), _flat_portfolio(), _book(),
                                      Mode.PAPER_RUNNING)
    assert out.reason is ReasonCode.G2_NON_JEV_SOURCE


def test_live_refuses_non_jev_sources(tmp_path: Path) -> None:
    errors = impl("src.common.errors")
    with pytest.raises(errors.ConfigError):
        _engine(tmp_path, mode="live", allowed=frozenset({"jev", "random_control"}))


def test_entries_per_day_are_counted(tmp_path: Path) -> None:
    eng = _engine(tmp_path)
    for _ in range(RiskLimits().max_entries_per_day):
        eng.authorize(make_decision(), make_envelope(), _flat_portfolio(), _book(), Mode.PAPER_RUNNING)
    out = eng.authorize(make_decision(), make_envelope(), _flat_portfolio(), _book(), Mode.PAPER_RUNNING)
    assert out.reason is ReasonCode.G9_MAX_ENTRIES


def test_on_tick_returns_halt_actions_at_15_percent(tmp_path: Path) -> None:
    cb, pf = impl("src.risk.circuit_breakers"), impl("src.execution.portfolio")
    eng = _engine(tmp_path)
    view = pf.PortfolioView(equity=8_500.0, cash=8_500.0, positions=(), gross_notional=0.0)
    acts = eng.on_tick(view, T0)
    assert eng.dd.tier is DrawdownTier.HALT
    assert any(isinstance(a, cb.TripKillSwitch) for a in acts)
