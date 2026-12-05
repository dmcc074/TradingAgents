"""Phase 5 audit: after ≥ 3 consecutive Reflex fallbacks the trader goes DEGRADED. It must PROBE Reflex on the
heartbeat and resume when Reflex is healthy again. On the Gate 4 build DEGRADED suppressed every wake-up, so the
recovery path was unreachable and the trader never decided again (deadlock)."""

from __future__ import annotations

from pathlib import Path

import pytest

from specs.schemas import CostScenario, FallbackReason, RiskLimits, StrategyConfig
from tests.conftest import impl
from tests.replay.test_replay_trades import AlwaysLong


@pytest.fixture(scope="module")
def files(tmp_path_factory: pytest.TempPathFactory) -> list[Path]:
    from tests.replay.make_fixture import generate

    return generate(tmp_path_factory.mktemp("btc_9h_degraded"), hours=9.0, seed=11)


class FlakyThenLong(AlwaysLong):
    """First three calls fall back (e.g. Jev timeouts), then a clean confident long."""

    async def decide(self, env):
        if self.calls < 3:
            self.calls += 1
            fb, ids = impl("src.reflex.fallback"), impl("src.common.ids")
            return fb.fallback_decision(env, decision_id=ids.decision_id_for(env.symbol, env.as_of_ts),
                                        decision_ts=env.built_ts, reason=FallbackReason.TIMEOUT)
        return await super().decide(env)


async def test_reflex_outage_degrades_then_recovers_and_trades(tmp_path: Path, files: list[Path]) -> None:
    replay, journal_mod = impl("src.backtest.replay"), impl("src.common.journal")
    profile = CostScenario(name="perps", venue_kind="perp", maker_bp=2, taker_bp=5, entry_liquidity="taker",
                           source_url="https://www.kraken.com/pro/fees", retrieved="2026-12-05")
    arm = FlakyThenLong()
    r = await replay.run_replay(files, arm, profile=profile, strategy=StrategyConfig(), limits=RiskLimits(),
                                journal_path=tmp_path / "j.sqlite3")
    assert arm.calls > 3, "DEGRADED must still probe Reflex on the heartbeat"
    assert r.trades, "after recovery the trader must trade again"
    j = journal_mod.Journal(r.journal_path)
    j.start_sync()
    try:
        modes = [m for (m,) in j.rows("SELECT to_mode FROM mode_transitions ORDER BY id")]
    finally:
        j.close_sync()
    i = modes.index("DEGRADED")
    assert "PAPER_RUNNING" in modes[i + 1:], modes                    # recovered
