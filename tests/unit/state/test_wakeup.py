"""RED: deterministic wake-up filter — Jev is only called when a threshold fires (02 L3, spec 01 §2.2)."""

from __future__ import annotations

import json

import pytest

from specs.schemas import Mode, WakeupConfig
from tests.conftest import TYPICAL_SNAPSHOT, make_envelope, snapshot_from


def _env(**patch: dict):
    d = json.loads(json.dumps(TYPICAL_SNAPSHOT))
    for block, values in patch.items():
        d[block].update(values)
    return make_envelope(snapshot_from(d))


def _ctx(**kw):
    from tests.conftest import impl
    w = impl("src.state.wakeup")
    base = dict(mode=Mode.PAPER_RUNNING, in_position=False, cooldown_active=False, minutes_since_last_call=5.0,
                last_rv_ratio=0.84, r5m_sigma_bp=20.0)
    base.update(kw)
    return w.WakeContext(**base)


def _filter():
    from tests.conftest import impl
    return impl("src.state.wakeup").WakeupFilter(WakeupConfig())


def test_stagnant_bar_does_not_wake() -> None:
    d = _filter().should_wake(_env(), _ctx())           # |r_5m| 12 < 1.5·20, vol_z 0.9, no shifts
    assert d.wake is False and d.triggers == ()


def test_return_shock_wakes() -> None:
    d = _filter().should_wake(_env(px={"r_5m_bp": -31}), _ctx())   # 31 ≥ 1.5·20
    assert d.wake and "return_shock" in d.triggers


def test_volume_shock_wakes() -> None:
    assert "volume_shock" in _filter().should_wake(_env(flow={"vol_z": 2.0}), _ctx()).triggers


def test_vol_regime_crossing_wakes() -> None:
    d = _filter().should_wake(_env(vol={"rv_ratio": 1.52}), _ctx(last_rv_ratio=1.40))
    assert "vol_regime_shift" in d.triggers


def test_book_shift_requires_imbalance_and_thin_depth() -> None:
    f = _filter()
    assert "book_shift" not in f.should_wake(_env(flow={"obi_d5m": -0.35}), _ctx()).triggers
    assert "book_shift" in f.should_wake(_env(flow={"obi_d5m": -0.35, "depth_vs_7d": 0.6}), _ctx()).triggers


def test_in_position_always_wakes() -> None:
    assert "in_position" in _filter().should_wake(_env(), _ctx(in_position=True)).triggers


def test_heartbeat_after_60_minutes_or_first_call() -> None:
    f = _filter()
    assert "heartbeat" in f.should_wake(_env(), _ctx(minutes_since_last_call=60.0)).triggers
    assert "heartbeat" in f.should_wake(_env(), _ctx(minutes_since_last_call=None)).triggers


@pytest.mark.parametrize("mode", [Mode.HALTED, Mode.PAUSED_DAILY, Mode.REFUSED])
def test_suppressed_in_halted_or_paused_modes(mode: Mode) -> None:
    d = _filter().should_wake(_env(px={"r_5m_bp": -500}), _ctx(mode=mode))
    assert d.wake is False


def test_suppressed_when_flat_and_in_cooldown() -> None:
    d = _filter().should_wake(_env(px={"r_5m_bp": -500}), _ctx(cooldown_active=True))
    assert d.wake is False
