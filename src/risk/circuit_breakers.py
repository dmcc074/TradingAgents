"""The L8 risk ladder: 3 % daily loss · 5 % step-down · 10 % reduce-only · 15 % halt + kill switch.

Boundaries are INCLUSIVE with a relative epsilon: a threshold is reached iff loss ≥ threshold·ref·(1 − 1e-9).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from specs.schemas import DrawdownTier, Mode, RiskLimits, RiskState, Severity

UTC = timezone.utc
REL_EPS = 1e-9
_ORDER = {DrawdownTier.NONE: 0, DrawdownTier.STEP_DOWN: 1, DrawdownTier.REDUCE_ONLY: 2, DrawdownTier.HALT: 3}


def tier_rank(t: DrawdownTier) -> int:
    return _ORDER[t]


def _reached(loss: float, threshold: float, ref: float) -> bool:
    return loss >= threshold * ref * (1 - REL_EPS)


# ----------------------------------------------------------------------------- actions
@dataclass(frozen=True)
class FlattenAll:
    reason: str


@dataclass(frozen=True)
class EnterMode:
    mode: Mode
    reason: str


@dataclass(frozen=True)
class TripKillSwitch:
    reason: str


@dataclass(frozen=True)
class Escalate:
    kind: str
    severity: Severity


RiskAction = FlattenAll | EnterMode | TripKillSwitch | Escalate


def ladder_actions(prev: DrawdownTier, new: DrawdownTier, daily_breached_now: bool) -> list[RiskAction]:
    acts: list[RiskAction] = []
    if tier_rank(new) > tier_rank(prev):
        if new is DrawdownTier.STEP_DOWN:
            acts.append(Escalate(kind="drawdown_step_down", severity=Severity.WARN))
        elif new is DrawdownTier.REDUCE_ONLY:
            acts += [EnterMode(Mode.REDUCE_ONLY, "drawdown ≥ 10 %"),
                     Escalate(kind="brain_review_drawdown", severity=Severity.CRITICAL)]
        elif new is DrawdownTier.HALT:
            acts += [FlattenAll("drawdown ≥ 15 %"), TripKillSwitch("drawdown ≥ 15 %"),
                     EnterMode(Mode.HALTED, "drawdown ≥ 15 %"),
                     Escalate(kind="drawdown_halt", severity=Severity.CRITICAL)]
    if daily_breached_now and new is not DrawdownTier.HALT:
        acts += [FlattenAll("daily loss ≥ 3 %"), EnterMode(Mode.PAUSED_DAILY, "daily loss ≥ 3 %"),
                 Escalate(kind="daily_loss_halt", severity=Severity.CRITICAL)]
    return acts


# ----------------------------------------------------------------------------- monitors
class DrawdownMonitor:
    def __init__(self, limits: RiskLimits, starting_equity: float, *, hwm: float | None = None,
                 tier: DrawdownTier = DrawdownTier.NONE) -> None:
        if starting_equity <= 0:
            raise ValueError("starting equity must be positive")
        self.limits = limits
        self._hwm = max(starting_equity, hwm or 0.0)
        self._tier = tier
        self._last_equity = starting_equity

    @property
    def hwm(self) -> float:
        return self._hwm

    @property
    def tier(self) -> DrawdownTier:
        return self._tier

    def drawdown(self, equity: float | None = None) -> float:
        e = self._last_equity if equity is None else equity
        return (self._hwm - e) / self._hwm

    def _raw_tier(self, equity: float) -> DrawdownTier:
        loss, lim = self._hwm - equity, self.limits
        if _reached(loss, lim.dd_halt, self._hwm):
            return DrawdownTier.HALT
        if _reached(loss, lim.dd_reduce_only, self._hwm):
            return DrawdownTier.REDUCE_ONLY
        if _reached(loss, lim.dd_step_down, self._hwm):
            return DrawdownTier.STEP_DOWN
        return DrawdownTier.NONE

    def update(self, equity: float) -> DrawdownTier:
        self._last_equity = equity
        if self._tier is DrawdownTier.HALT:
            return self._tier                                      # never clears
        self._hwm = max(self._hwm, equity)
        raw = self._raw_tier(equity)
        if tier_rank(raw) > tier_rank(self._tier):
            self._tier = raw                                       # escalate automatically
        elif self._tier is DrawdownTier.STEP_DOWN and raw is DrawdownTier.NONE:
            if self.drawdown(equity) < self.limits.step_down_clear_below:
                self._tier = DrawdownTier.NONE                     # hysteresis: clears only below 3 %
        return self._tier

    def export_state(self) -> dict[str, object]:
        return {"hwm": self._hwm, "tier": self._tier.value}

    def acknowledge_reduce_only(self) -> bool:
        """Operator acknowledgement; succeeds only in REDUCE_ONLY with drawdown back under 10 %."""
        if self._tier is not DrawdownTier.REDUCE_ONLY:
            return False
        if tier_rank(self._raw_tier(self._last_equity)) >= tier_rank(DrawdownTier.REDUCE_ONLY):
            return False
        dd = self.drawdown()
        self._tier = (DrawdownTier.STEP_DOWN if dd >= self.limits.step_down_clear_below else DrawdownTier.NONE)
        return True


def next_utc_midnight(ts: datetime) -> datetime:
    d = ts.astimezone(UTC)
    return datetime(d.year, d.month, d.day, tzinfo=UTC) + timedelta(days=1)


class DailyLossMonitor:
    def __init__(self, limits: RiskLimits) -> None:
        self.limits = limits
        self._day: datetime | None = None
        self.day_start_equity: float | None = None
        self._halted_until: datetime | None = None
        self._last_equity: float | None = None

    def restore(self, day: datetime, day_start_equity: float, halted_until: datetime | None) -> None:
        self._day = next_utc_midnight(day) - timedelta(days=1)
        self.day_start_equity = day_start_equity
        self._halted_until = halted_until

    def update(self, equity: float, now: datetime) -> bool:
        day = next_utc_midnight(now) - timedelta(days=1)
        if self._day != day:
            self._day = day
            self.day_start_equity = equity
            self._halted_until = None
        self._last_equity = equity
        if self._halted_until is not None and now >= self._halted_until:
            self._halted_until = None
        if self._halted_until is None and self.day_start_equity:
            if _reached(self.day_start_equity - equity, self.limits.daily_loss_limit, self.day_start_equity):
                self._halted_until = next_utc_midnight(now)
        return self._halted_until is not None

    def halted_until(self) -> datetime | None:
        return self._halted_until

    def export_state(self) -> dict[str, object]:
        return {"day": self._day.isoformat() if self._day else None, "day_start_equity": self.day_start_equity,
                "halted_until": self._halted_until.isoformat() if self._halted_until else None}

    def loss_frac(self) -> float:
        if not self.day_start_equity or self._last_equity is None:
            return 0.0
        return max(0.0, (self.day_start_equity - self._last_equity) / self.day_start_equity)


class CooldownTracker:
    """After a losing trade: no new entry for ``cooldown_bars_after_loss`` bars; after N consecutive losses,
    pause for ``consecutive_loss_pause_min`` minutes."""

    def __init__(self, limits: RiskLimits, bar_s: int = 300) -> None:
        self.limits = limits
        self.bar = timedelta(seconds=bar_s)
        self._until: dict[str, datetime] = {}
        self.consecutive_losses = 0

    def on_trade_closed(self, symbol: str, pnl: float, closed_ts: datetime) -> None:
        if pnl < 0:
            self.consecutive_losses += 1
            until = closed_ts + self.bar * self.limits.cooldown_bars_after_loss
            if self.consecutive_losses >= self.limits.consecutive_loss_pause_n:
                until = max(until, closed_ts + timedelta(minutes=self.limits.consecutive_loss_pause_min))
                self.consecutive_losses = 0                          # the pause served the streak
            self._until[symbol] = max(until, self._until.get(symbol, until))
        else:
            self.consecutive_losses = 0

    def export_state(self) -> dict[str, object]:
        return {"until": {s: t.isoformat() for s, t in sorted(self._until.items())},
                "consecutive_losses": self.consecutive_losses}

    def restore_state(self, d: dict) -> None:  # type: ignore[type-arg]
        self._until = {s: datetime.fromisoformat(t) for s, t in d["until"].items()}
        self.consecutive_losses = int(d["consecutive_losses"])

    def blocked(self, symbol: str, now: datetime) -> bool:
        until = self._until.get(symbol)
        return until is not None and now < until


def code_risk_state(tier: DrawdownTier, daily_loss_frac: float, degraded: bool, *, limits: RiskLimits) -> RiskState:
    """Code's own risk view (gate G8). STEP_DOWN stays SAFE: its response is smaller limits, not a block.

    Thresholds come from RiskLimits (daily_loss_limit → DANGER, caution_daily_loss → CAUTION), with the same
    inclusive epsilon as DailyLossMonitor so both agree at the boundary.

    Loss streaks are NOT a risk state: a streak-based CAUTION would block entries until a win that can then never
    happen (deadlock). Streaks are handled by CooldownTracker's time-boxed pause (N losses → pause, L8 config).
    """
    if (degraded or tier_rank(tier) >= tier_rank(DrawdownTier.REDUCE_ONLY)
            or _reached(daily_loss_frac, limits.daily_loss_limit, 1.0)):
        return RiskState.DANGER
    if _reached(daily_loss_frac, limits.caution_daily_loss, 1.0):
        return RiskState.CAUTION
    return RiskState.SAFE
