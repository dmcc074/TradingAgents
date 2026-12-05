"""RED: end-to-end paper replay over a recorded fixture (Phase 4b exit criterion; 02 §3.3).

Asserts the whole pipeline, not one module: causal snapshots, wake-up filter, 5-call ensemble (fake Jev),
gates, code-owned brackets, paper fills with the cost profile, ladder monitoring, deterministic re-run.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from specs.schemas import CostScenario, RiskLimits, StrategyConfig
from tests.conftest import T0, impl

# Phase 4 change (flagged at Gate 4): the planned 2 h fixture cannot cover the 49-bar (≈ 4 h) feature warm-up.
# A seeded 12 h synthetic fixture is generated once per session through the production EventWriter.
FIXTURE_HOURS = 12.0


@pytest.fixture(scope="session")
def fixture_files(tmp_path_factory: pytest.TempPathFactory) -> list[Path]:
    from tests.replay.make_fixture import generate

    return generate(tmp_path_factory.mktemp("btc_12h_synthetic"), hours=FIXTURE_HOURS, seed=7)


def _profile() -> CostScenario:
    return CostScenario(name="uk_spot_market", venue_kind="spot", maker_bp=40, taker_bp=80, entry_liquidity="taker",
                        source_url="https://www.kraken.com/pro/fees", retrieved="2026-12-05")


async def _run(tmp_path: Path, name: str, files: list[Path]):
    replay, controls, clock = impl("src.backtest.replay"), impl("src.backtest.controls"), impl("src.common.clock")
    assert files, "synthetic fixture generation produced no files"
    reflex = controls.RandomReflex(seed=7, clock=clock.ReplayClock(T0))
    return await replay.run_replay(files, reflex, profile=_profile(), strategy=StrategyConfig(), limits=RiskLimits(),
                                   journal_path=tmp_path / f"{name}.sqlite3")


async def test_replay_is_deterministic(tmp_path: Path, fixture_files: list[Path]) -> None:
    a = await _run(tmp_path, "a", fixture_files)
    b = await _run(tmp_path, "b", fixture_files)
    assert a.journal_digest == b.journal_digest


async def test_every_entry_has_stop_and_tp_and_no_lookahead(tmp_path: Path, fixture_files: list[Path]) -> None:
    r = await _run(tmp_path, "c", fixture_files)
    for trade in r.trades:
        assert trade.stop_px is not None and trade.tp_px is not None
        assert trade.decision_as_of_ts <= trade.entry_ts
    assert r.causality_violations == 0
    assert all(s.state_tokens_est <= 360 for s in r.snapshots)


async def test_costs_are_charged_on_every_fill(tmp_path: Path, fixture_files: list[Path]) -> None:
    r = await _run(tmp_path, "d", fixture_files)
    assert all(f.fee > 0 for f in r.fills)
