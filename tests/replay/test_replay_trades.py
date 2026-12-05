"""Replay must actually TRADE when a decision passes every gate. The random arm may legitimately produce zero
entries, which would make the original end-to-end assertions vacuous; a scripted always-long arm forces entries."""

from __future__ import annotations

from pathlib import Path

import pytest

from specs.schemas import CostScenario, Direction, MapperThresholds, Regime, RiskLimits, RiskState, StrategyConfig
from tests.conftest import impl


@pytest.fixture(scope="module")
def files(tmp_path_factory: pytest.TempPathFactory) -> list[Path]:
    from tests.replay.make_fixture import generate

    return generate(tmp_path_factory.mktemp("btc_9h"), hours=9.0, seed=11)


class AlwaysLong:
    """Scripted control: a clean, confident long on every wake-up (labelled rule_baseline)."""

    def __init__(self) -> None:
        self.calls = 0

    async def decide(self, env):
        ens, mapper, ids = impl("src.reflex.ensemble"), impl("src.reflex.mapper"), impl("src.common.ids")
        self.calls += 1
        stats = ens.EnsembleStats(
            regime={Regime.TRENDING: 0.8, Regime.MEAN_REVERTING: 0.1, Regime.HIGH_VOL: 0.1, Regime.CRISIS: 0.0},
            direction={Direction.LONG: 0.95, Direction.SHORT: 0.02, Direction.FLAT: 0.03},
            direction_conf_vendor=0.92, toxic_noul=0.05, setup=(0.0, 0.1, 0.6, 0.3),
            risk={RiskState.SAFE: 0.9, RiskState.CAUTION: 0.08, RiskState.DANGER: 0.02}, samples_requested=5,
            samples_ok=5, direction_disagreement=0.0, direction_consensus=1.0, regime_disagreement=0.0,
            direction_pmax_std=0.0, toxic_noul_std=0.0, latency_ms=0, input_tokens=0)
        return mapper.map_to_decision(stats, env, decision_id=ids.decision_id_for(env.symbol, env.as_of_ts),
                                      decision_ts=env.built_ts, model_id=None, th=MapperThresholds(),
                                      source="rule_baseline")


async def test_gated_entries_trade_with_brackets_fees_and_shadow_labels(tmp_path: Path, files: list[Path]) -> None:
    replay, journal_mod = impl("src.backtest.replay"), impl("src.common.journal")
    profile = CostScenario(name="perps", venue_kind="perp", maker_bp=2, taker_bp=5, entry_liquidity="taker",
                           source_url="https://www.kraken.com/pro/fees", retrieved="2026-12-05")
    arm = AlwaysLong()
    r = await replay.run_replay(files, arm, profile=profile, strategy=StrategyConfig(), limits=RiskLimits(),
                                journal_path=tmp_path / "j.sqlite3")
    assert arm.calls > 0 and r.decisions == arm.calls
    assert r.trades, "a clean long on every wake-up must produce at least one entry"
    assert r.causality_violations == 0
    for tr in r.trades:
        assert tr.stop_px < tr.entry_px * 1.001 and tr.tp_px > tr.entry_px * 0.999
        assert tr.decision_as_of_ts <= tr.entry_ts and tr.exit_ts is not None
    assert r.fills and all(f.fee > 0 for f in r.fills)
    j = journal_mod.Journal(r.journal_path)
    j.start_sync()
    try:
        legs = {leg for (leg,) in j.rows("SELECT DISTINCT leg FROM orders")}
        assert {"entry", "stop", "tp"} <= legs                       # L7: brackets on every entry
        n_out = j.rows("SELECT COUNT(*) FROM outcomes")[0][0]
        assert n_out > 0                                              # shadow labels for the nightly Brier
    finally:
        j.close_sync()
