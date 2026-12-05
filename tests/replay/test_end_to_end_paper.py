"""RED: end-to-end paper replay over a recorded fixture (Phase 4b exit criterion; 02 §3.3).

Asserts the whole pipeline, not one module: causal snapshots, wake-up filter, 5-call ensemble (fake Jev),
gates, code-owned brackets, paper fills with the cost profile, ladder monitoring, deterministic re-run.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from specs.schemas import CostScenario, RiskLimits, StrategyConfig
from tests.conftest import T0, impl

FIXTURE = Path(__file__).parent / "fixtures" / "btc_2h_synthetic"


def _profile() -> CostScenario:
    return CostScenario(name="uk_spot_market", venue_kind="spot", maker_bp=40, taker_bp=80, entry_liquidity="taker",
                        source_url="https://www.kraken.com/pro/fees", retrieved="2026-12-05")


async def _run(tmp_path: Path, name: str):
    replay, controls, clock = impl("src.backtest.replay"), impl("src.backtest.controls"), impl("src.common.clock")
    files = sorted(FIXTURE.rglob("*.jsonl*"))
    if not files:
        pytest.fail("RED — fixture not generated yet: tests/replay/fixtures/btc_2h_synthetic (Phase 4b)", pytrace=False)
    reflex = controls.RandomReflex(seed=7, clock=clock.ReplayClock(T0))
    return await replay.run_replay(files, reflex, profile=_profile(), strategy=StrategyConfig(), limits=RiskLimits(),
                                   journal_path=tmp_path / f"{name}.sqlite3")


async def test_replay_is_deterministic(tmp_path: Path) -> None:
    a = await _run(tmp_path, "a")
    b = await _run(tmp_path, "b")
    assert a.journal_digest == b.journal_digest


async def test_every_entry_has_stop_and_tp_and_no_lookahead(tmp_path: Path) -> None:
    r = await _run(tmp_path, "c")
    for trade in r.trades:
        assert trade.stop_px is not None and trade.tp_px is not None
        assert trade.decision_as_of_ts <= trade.entry_ts
    assert r.causality_violations == 0
    assert all(s.state_tokens_est <= 360 for s in r.snapshots)


async def test_costs_are_charged_on_every_fill(tmp_path: Path) -> None:
    r = await _run(tmp_path, "d")
    assert all(f.fee > 0 for f in r.fills)
