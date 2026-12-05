"""RED: fractional Kelly sizing from calibrated p (spec 01 §2.4 worked example; 02 L8 step-down)."""

from __future__ import annotations

import pytest

from specs.schemas import DrawdownTier, ReasonCode, RiskLimits
from tests.conftest import impl

S, T, C = 0.0042, 0.0084, 0.0011          # spec 01 §2.4 hypothetical: stop 42 bp, TP 84 bp, costs 11 bp


def test_payoff_breakeven_and_kelly() -> None:
    k = impl("src.risk.kelly")
    b = k.payoff_ratio(S, T, C)
    assert b == pytest.approx(73 / 53)
    assert k.breakeven_p(b) == pytest.approx(1 / (1 + 73 / 53))
    assert k.kelly_fraction(0.5, b) == pytest.approx(0.5 - 0.5 / (73 / 53))


def _size(p_cal, tier=DrawdownTier.NONE, cold=None, gross_used=0.0, equity=10_000.0):
    k, lim = impl("src.risk.kelly"), impl("src.risk.limits")
    return k.size_position(p_cal=p_cal, b=k.payoff_ratio(S, T, C), stop_frac=S, cost_frac=C, equity=equity,
                           price=100.0, lot_size=0.001, min_notional=10.0, gross_used=gross_used,
                           eff=lim.effective_limits(RiskLimits(), tier), edge_buffer=0.03, cold_start_paper_risk=cold)


def test_risk_cap_binds_before_quarter_kelly() -> None:
    r = _size(0.50)                         # quarter Kelly = 3.4 % > 0.5 % cap
    assert r.reject is None and r.risk_frac == pytest.approx(0.005)
    assert r.notional == pytest.approx(0.005 * 10_000 / (S + C), rel=1e-3)
    assert r.qty == pytest.approx(94.339, abs=1e-3)       # floored to lot size


def test_step_down_halves_risk_cap() -> None:
    r = _size(0.50, tier=DrawdownTier.STEP_DOWN)
    assert r.risk_frac == pytest.approx(0.0025)


def test_no_edge_below_breakeven_plus_buffer() -> None:
    r = _size(0.45)                         # breakeven 0.4206 + 0.03 = 0.4506
    assert r.reject is ReasonCode.G11_NO_EDGE and r.qty == 0.0


def test_cold_start_paper_uses_fixed_small_risk_and_live_refuses() -> None:
    assert _size(None, cold=0.001).risk_frac == pytest.approx(0.001)
    assert _size(None, cold=None).reject is ReasonCode.G11_NOT_CALIBRATED


def test_gross_cap_limits_notional() -> None:
    r = _size(0.50, gross_used=14_000.0)    # gross cap 1.5 × 10 000 = 15 000 → only 1 000 left
    assert r.notional <= 1_000.0 + 1e-6
