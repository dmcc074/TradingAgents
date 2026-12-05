"""Deterministic rule-based Reflex: the reference implementation and the edge-evaluation control arm.

It never trades live (gate G2 admits only source == "jev"); replays may admit it explicitly.
"""

from __future__ import annotations

from dataclasses import dataclass

from specs.schemas import Direction, MapperThresholds, ReflexDecision, Regime, RiskState, SnapshotEnvelope
from src.common.clock import Clock
from src.common.ids import decision_id_for
from src.reflex.ensemble import EnsembleStats
from src.reflex.mapper import map_to_decision


@dataclass(frozen=True)
class RuleBaselineConfig:
    trend_r1h_bp: int = 40          # |1 h return| that counts as a trend
    confirm_r4h_bp: int = 0         # 4 h return must agree in sign beyond this
    max_spread_bp: float = 3.0      # wider → treat flow as toxic
    crisis_rv_1h_pct: float = 250.0
    caution_rv_ratio: float = 1.5


class RuleBaselineReflex:
    def __init__(self, cfg: RuleBaselineConfig | None = None, clock: Clock | None = None) -> None:
        if clock is None:
            raise ValueError("clock is required")
        self.cfg = cfg or RuleBaselineConfig()
        self.clock = clock
        self.th = MapperThresholds()

    def stats_for(self, env: SnapshotEnvelope) -> EnsembleStats:
        s, c = env.model_snapshot, self.cfg
        up = s.px.r_1h_bp >= c.trend_r1h_bp and s.px.r_4h_bp > c.confirm_r4h_bp and s.px.vs_ema50_bp > 0
        down = s.px.r_1h_bp <= -c.trend_r1h_bp and s.px.r_4h_bp < -c.confirm_r4h_bp and s.px.vs_ema50_bp < 0
        if up:
            d = {Direction.LONG: 0.92, Direction.SHORT: 0.03, Direction.FLAT: 0.05}
        elif down:
            d = {Direction.LONG: 0.03, Direction.SHORT: 0.92, Direction.FLAT: 0.05}
        else:
            d = {Direction.LONG: 0.05, Direction.SHORT: 0.05, Direction.FLAT: 0.90}
        crisis = s.vol.rv_1h_pct >= c.crisis_rv_1h_pct
        regime = ({Regime.TRENDING: 0.1, Regime.MEAN_REVERTING: 0.1, Regime.HIGH_VOL: 0.3, Regime.CRISIS: 0.5}
                  if crisis else
                  {Regime.TRENDING: 0.7, Regime.MEAN_REVERTING: 0.1, Regime.HIGH_VOL: 0.2, Regime.CRISIS: 0.0}
                  if (up or down) else
                  {Regime.TRENDING: 0.1, Regime.MEAN_REVERTING: 0.7, Regime.HIGH_VOL: 0.2, Regime.CRISIS: 0.0})
        risk = ({RiskState.SAFE: 0.3, RiskState.CAUTION: 0.5, RiskState.DANGER: 0.2}
                if s.vol.rv_ratio >= c.caution_rv_ratio else
                {RiskState.SAFE: 0.85, RiskState.CAUTION: 0.10, RiskState.DANGER: 0.05})
        setup = (0.0, 0.2, 0.6, 0.2) if (up or down) else (0.6, 0.3, 0.1, 0.0)
        toxic = 0.6 if s.flow.spread_bp > c.max_spread_bp else 0.1
        conf = max(0.0, (max(d.values()) - 1 / 3) / (2 / 3))
        # deterministic: represented as K identical samples (zero disagreement)
        return EnsembleStats(regime=regime, direction=d, direction_conf_vendor=conf, toxic_noul=toxic, setup=setup,
                             risk=risk, samples_requested=5, samples_ok=5, direction_disagreement=0.0,
                             direction_consensus=1.0, regime_disagreement=0.0, direction_pmax_std=0.0,
                             toxic_noul_std=0.0, latency_ms=0, input_tokens=0)

    async def decide(self, env: SnapshotEnvelope) -> ReflexDecision:
        return map_to_decision(self.stats_for(env), env, decision_id=decision_id_for(env.symbol, env.as_of_ts),
                               decision_ts=self.clock.now(), model_id=None, th=self.th, source="rule_baseline")
