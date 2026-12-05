"""Process mode state machine (02 §8) and the live guard.

The live guard ALWAYS refuses in this build: no live exchange adapter exists until the operator selects a
venue (spec 01 §2.1). A paper process can never reach LIVE_RUNNING.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Mapping

from specs.schemas import ExecutionMode, Mode, ModeTransition
from src.common.clock import Clock
from src.common.journal import Journal

_RUN = frozenset({Mode.PAPER_RUNNING, Mode.LIVE_RUNNING})

ALLOWED_TRANSITIONS: Final[Mapping[Mode, frozenset[Mode]]] = {
    Mode.BOOT: frozenset({Mode.PREFLIGHT}),
    Mode.PREFLIGHT: frozenset({Mode.PAPER_RUNNING, Mode.LIVE_RUNNING, Mode.REFUSED, Mode.HALTED}),
    Mode.PAPER_RUNNING: frozenset({Mode.DEGRADED, Mode.PAUSED_DAILY, Mode.REDUCE_ONLY, Mode.HALTED}),
    Mode.LIVE_RUNNING: frozenset({Mode.DEGRADED, Mode.PAUSED_DAILY, Mode.REDUCE_ONLY, Mode.HALTED}),
    Mode.DEGRADED: frozenset({Mode.PAPER_RUNNING, Mode.LIVE_RUNNING, Mode.PAUSED_DAILY, Mode.REDUCE_ONLY,
                              Mode.HALTED}),
    Mode.PAUSED_DAILY: frozenset({Mode.PAPER_RUNNING, Mode.LIVE_RUNNING, Mode.REDUCE_ONLY, Mode.HALTED}),
    Mode.REDUCE_ONLY: frozenset({Mode.PAPER_RUNNING, Mode.LIVE_RUNNING, Mode.PAUSED_DAILY, Mode.HALTED}),
    Mode.HALTED: frozenset(),
    Mode.REFUSED: frozenset(),
}


class ModeController:
    def __init__(self, execution_mode: ExecutionMode, journal: Journal | None, clock: Clock) -> None:
        self.execution_mode = execution_mode
        self.journal = journal
        self.clock = clock
        self._mode = Mode.BOOT

    @property
    def mode(self) -> Mode:
        return self._mode

    @property
    def running_mode(self) -> Mode:
        return Mode.LIVE_RUNNING if self.execution_mode is ExecutionMode.LIVE else Mode.PAPER_RUNNING

    @property
    def entries_allowed(self) -> bool:
        return self._mode in _RUN

    def transition(self, to: Mode, reason: str) -> None:
        if to is self._mode:
            return
        if to not in ALLOWED_TRANSITIONS[self._mode]:
            raise ValueError(f"illegal mode transition {self._mode.value} → {to.value}")
        if to in _RUN and to is not self.running_mode:
            raise ValueError(f"{self.execution_mode.value} process cannot enter {to.value}")
        rec = ModeTransition(ts=self.clock.now(), from_mode=self._mode, to_mode=to, reason=reason)
        self._mode = to
        if self.journal is not None:
            self.journal.write(rec)

    def try_transition(self, to: Mode, reason: str) -> bool:
        try:
            self.transition(to, reason)
            return True
        except ValueError:
            return False


@dataclass(frozen=True)
class LiveGuardResult:
    ok: bool
    reasons: tuple[str, ...]


def live_guard(settings: object, kill_switch: object, calibrator: object, *, reconciled: bool,
               tls_ok: bool) -> LiveGuardResult:
    from src.common.config import Settings
    from src.common.errors import KillSwitchError
    from src.risk.calibration import Calibrator
    from src.risk.kill_switch import KillSwitch

    assert isinstance(settings, Settings) and isinstance(kill_switch, KillSwitch)
    assert isinstance(calibrator, Calibrator)
    reasons: list[str] = ["no live exchange adapter in this build (venue not selected, spec 01 §2.1)"]
    if settings.execution_mode is not ExecutionMode.LIVE:
        reasons.append("EXECUTION_MODE is not 'live'")
    if not settings.live_trading_confirmed:
        reasons.append("LIVE_TRADING_CONFIRMED is not exactly 'true'")
    try:
        kill_switch.check_armed()
    except KillSwitchError as exc:
        reasons.append(f"kill switch not armed: {exc}")
    if kill_switch.is_tripped():
        reasons.append("kill switch is tripped")
    if not calibrator.is_ready(300):
        reasons.append("no approved calibration artifact (cold start is paper-only)")
    if not reconciled:
        reasons.append("positions not reconciled")
    if not tls_ok:
        reasons.append("TLS self-test failed")
    return LiveGuardResult(ok=False, reasons=tuple(reasons))
