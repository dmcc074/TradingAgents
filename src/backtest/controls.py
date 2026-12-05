"""Random control arm for edge evaluation (spec 01 §8): seeded, deterministic per (seed, snapshot).

It is labelled ``random_control`` so gate G2 blocks it everywhere except offline replays that admit it explicitly.
"""

from __future__ import annotations

import hashlib
import random

from specs.schemas import Direction, MapperThresholds, ReflexDecision, Regime, RiskState, SnapshotEnvelope
from src.common.clock import Clock
from src.common.ids import decision_id_for
from src.reflex.ensemble import EnsembleStats
from src.reflex.mapper import map_to_decision


class RandomReflex:
    def __init__(self, seed: int, clock: Clock) -> None:
        self.seed = seed
        self.clock = clock
        self.th = MapperThresholds()

    def _rng(self, env: SnapshotEnvelope) -> random.Random:
        h = hashlib.sha256(f"{self.seed}|{env.symbol}|{env.as_of_ts.isoformat()}".encode()).hexdigest()
        return random.Random(h)

    async def decide(self, env: SnapshotEnvelope) -> ReflexDecision:
        rng = self._rng(env)
        side = rng.choice([Direction.LONG, Direction.SHORT, Direction.FLAT])
        p_max = round(rng.uniform(0.40, 0.98), 2)
        rest = round((1 - p_max) / 2, 4)
        d = {k: (p_max if k is side else rest) for k in Direction}
        conf = max(0.0, (p_max - 1 / 3) / (2 / 3))
        stats = EnsembleStats(
            regime={Regime.TRENDING: 0.4, Regime.MEAN_REVERTING: 0.3, Regime.HIGH_VOL: 0.3, Regime.CRISIS: 0.0},
            direction=d, direction_conf_vendor=conf, toxic_noul=round(rng.uniform(0.0, 0.4), 2),
            setup=(0.05, 0.15, 0.6, 0.2), risk={RiskState.SAFE: 0.8, RiskState.CAUTION: 0.15, RiskState.DANGER: 0.05},
            samples_requested=5, samples_ok=5, direction_disagreement=0.0, direction_consensus=1.0,
            regime_disagreement=0.0, direction_pmax_std=0.0, toxic_noul_std=0.0, latency_ms=0, input_tokens=0)
        return map_to_decision(stats, env, decision_id=decision_id_for(env.symbol, env.as_of_ts),
                               decision_ts=self.clock.now(), model_id=None, th=self.th, source="random_control")
