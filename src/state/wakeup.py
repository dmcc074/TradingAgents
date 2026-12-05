"""Deterministic wake-up filter (L3, spec 01 §2.2): Jev is called only when something happened."""

from __future__ import annotations

from dataclasses import dataclass

from specs.schemas import Mode, SnapshotEnvelope, WakeupConfig

_ELIGIBLE = frozenset({Mode.PAPER_RUNNING, Mode.LIVE_RUNNING})


@dataclass(frozen=True)
class WakeContext:
    mode: Mode
    in_position: bool
    cooldown_active: bool
    minutes_since_last_call: float | None      # None = never called → heartbeat fires
    last_rv_ratio: float | None                # rv_ratio at the previous call (crossing detection)
    r5m_sigma_bp: float                        # σ of 5 m returns over the trailing 288 closed bars
    # DEGRADED solely because of Reflex fallbacks: probe Reflex on the heartbeat so the trader can recover
    # (without a probe DEGRADED is a deadlock: nothing ever calls Reflex to prove it healthy again).
    reflex_probe: bool = False


@dataclass(frozen=True)
class WakeDecision:
    wake: bool
    triggers: tuple[str, ...]


class WakeupFilter:
    def __init__(self, cfg: WakeupConfig) -> None:
        self.cfg = cfg

    def _band(self, rv_ratio: float) -> int:
        return -1 if rv_ratio < self.cfg.rv_ratio_low else (1 if rv_ratio > self.cfg.rv_ratio_high else 0)

    def should_wake(self, env: SnapshotEnvelope, ctx: WakeContext) -> WakeDecision:
        if ctx.mode is Mode.DEGRADED and ctx.reflex_probe:
            due = ctx.minutes_since_last_call is None or ctx.minutes_since_last_call >= self.cfg.heartbeat_min
            return WakeDecision(due, ("reflex_probe",) if due else ())
        # suppressed: not in a running mode (HALTED, PAUSED_DAILY, REDUCE_ONLY, DEGRADED, ...) or flat in cooldown
        if ctx.mode not in _ELIGIBLE or (ctx.cooldown_active and not ctx.in_position):
            return WakeDecision(False, ())
        s, c = env.model_snapshot, self.cfg
        trig: list[str] = []
        if abs(s.px.r_5m_bp) >= c.ret_sigma_mult * ctx.r5m_sigma_bp and s.px.r_5m_bp != 0:
            trig.append("return_shock")
        if s.flow.vol_z >= c.vol_z:
            trig.append("volume_shock")
        if ctx.last_rv_ratio is not None and self._band(s.vol.rv_ratio) != self._band(ctx.last_rv_ratio):
            trig.append("vol_regime_shift")
        if abs(s.flow.obi_d5m) >= c.obi_shift and s.flow.depth_vs_7d < c.depth_thin:
            trig.append("book_shift")
        if abs(s.deriv.fund_z) >= c.fund_z:
            trig.append("funding_shock")
        if abs(s.deriv.oi_1h_pct) >= c.oi_d1h_pct:
            trig.append("oi_shock")
        if ctx.in_position:
            trig.append("in_position")
        if ctx.minutes_since_last_call is None or ctx.minutes_since_last_call >= c.heartbeat_min:
            trig.append("heartbeat")
        return WakeDecision(bool(trig), tuple(trig))
