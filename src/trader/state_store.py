"""Restart state (02 §7.1 "Process restart"): the L8 ladder and the paper account survive a restart.

Without this, every restart (systemd ``Restart=always`` after a crash) rebuilt the ladder from ``starting_equity``
and so silently escaped REDUCE_ONLY, the daily-loss pause, cooldowns and the entries cap, and dropped open
positions together with their stops.

One versioned JSON row in the journal (``trader_state``), written after every fill, every ladder change and every
bar close. Restore is FAIL-CLOSED: unreadable/unknown state, a recorded drawdown HALT, a local/exchange mismatch or a
position in a symbol that is no longer configured refuses the start (exit 2) until the operator acts:

    python -m src.main --reset-state --confirm      # archives the saved state; the next start is a fresh account
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, fields
from datetime import datetime
from typing import TYPE_CHECKING, Any

from specs.schemas import Direction, DrawdownTier, Mode
from src.common.errors import ConfigError
from src.execution.reconcile import reconcile
from src.risk.circuit_breakers import DrawdownMonitor

if TYPE_CHECKING:  # pragma: no cover
    from src.trader.loop import DecisionPipeline

STATE_VERSION = 1
STICKY_REASONS = frozenset({"unprotected"})        # operator review; "preflight" re-runs, "reflex" re-probes
FILL_PREFIX = "paper-"
log = logging.getLogger(__name__)


class StateRestoreError(ConfigError):
    """Saved restart state cannot be used safely; the trader refuses to start."""


@dataclass(frozen=True)
class RestoreReport:
    saved_ts: str
    unprotected: tuple[str, ...]           # restored positions without a resting stop
    sticky: tuple[str, ...]                # DEGRADED reasons carried over
    notes: tuple[str, ...]


def _dt(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v) if v else None


# ----------------------------------------------------------------------------- capture
def capture(p: "DecisionPipeline") -> dict[str, Any]:
    trades = {}
    for sym, tr in sorted(p.open_trades.items()):
        d: dict[str, Any] = {}
        for f in fields(tr):
            v = getattr(tr, f.name)
            d[f.name] = (v.isoformat() if isinstance(v, datetime) else v.value if isinstance(v, Direction)
                         else str(v) if f.name == "decision_id" else v)
        trades[sym] = d
    return {
        "version": STATE_VERSION,
        "saved_ts": p.clock.now().isoformat(),
        "exchange": p.exchange.export_state(),
        "portfolio": p.portfolio.export_state(),
        "drawdown": p.risk.dd.export_state(),
        "daily": p.risk.daily.export_state(),
        "cooldowns": p.risk.cooldowns.export_state(),
        "entries": p.risk.export_entries(),
        "open_trades": trades,
        "degraded_sticky": sorted(p.degraded_reasons & STICKY_REASONS),
    }


# ----------------------------------------------------------------------------- restore
async def restore(p: "DecisionPipeline", data: dict[str, Any], *, min_fill_seq: int = 0) -> RestoreReport:
    from uuid import UUID

    from src.trader.loop import TradeRecord

    if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
        raise StateRestoreError(f"unknown trader_state version {data.get('version') if isinstance(data, dict) else '?'}"
                                f" (expected {STATE_VERSION}); inspect it, then reset with --reset-state --confirm")
    try:
        dd = data["drawdown"]
        tier = DrawdownTier(dd["tier"])
        if tier is DrawdownTier.HALT:
            raise StateRestoreError("a drawdown HALT (≥ 15 %) is recorded: review, then reset with "
                                    "`python -m src.main --reset-state --confirm` (removing the kill switch alone is "
                                    "not a reset)")
        unknown = sorted(set(data["exchange"]["positions"]) - set(p.syms))
        if unknown:
            raise StateRestoreError(f"open position(s) in {', '.join(unknown)} but trader.symbols is "
                                    f"{sorted(p.syms)}: add the symbol back or reset the state")
        p.exchange.restore_state(data["exchange"], min_fill_seq=min_fill_seq)
        p.portfolio.restore_state(data["portfolio"])
        open_orders = p.exchange.open_orders()
        rec = reconcile(p.portfolio.view(), await p.exchange.positions(), open_orders)
        if rec.mismatches:
            raise StateRestoreError("saved portfolio and paper exchange disagree: " + "; ".join(rec.mismatches))
        equity = p.portfolio.view().equity
        if not equity > 0:
            raise StateRestoreError(f"restored equity {equity} is not positive")
        p.risk.dd = DrawdownMonitor(p.risk.limits, equity, hwm=float(dd["hwm"]), tier=tier)
        daily = data["daily"]
        if daily["day"] is not None and daily["day_start_equity"] is not None:
            p.risk.daily.restore(_dt(daily["day"]), float(daily["day_start_equity"]),  # type: ignore[arg-type]
                                 _dt(daily["halted_until"]))
        p.risk.cooldowns.restore_state(data["cooldowns"])
        p.risk.restore_entries(data["entries"])
        for sym, t in data["open_trades"].items():
            p.open_trades[sym] = TradeRecord(
                decision_id=UUID(t["decision_id"]), symbol=t["symbol"], side=Direction(t["side"]),
                decision_as_of_ts=_dt(t["decision_as_of_ts"]), entry_ts=_dt(t["entry_ts"]),  # type: ignore[arg-type]
                entry_px=float(t["entry_px"]), qty=float(t["qty"]), stop_px=float(t["stop_px"]),
                tp_px=float(t["tp_px"]), time_stop_ts=_dt(t["time_stop_ts"]),  # type: ignore[arg-type]
                exit_ts=_dt(t.get("exit_ts")), exit_px=t.get("exit_px"), pnl=t.get("pnl"))
    except StateRestoreError:
        raise
    except (KeyError, TypeError, ValueError, RuntimeError) as exc:
        raise StateRestoreError(f"trader_state is unreadable ({exc!r}); inspect it, then reset with "
                                "--reset-state --confirm") from exc
    notes = (f"restored state saved {data.get('saved_ts')}: equity {equity:.2f}, HWM {p.risk.dd.hwm:.2f}, "
             f"tier {tier.value}, {len(data['exchange']['positions'])} open position(s)",)
    return RestoreReport(saved_ts=str(data.get("saved_ts")), unprotected=rec.unprotected,
                         sticky=tuple(r for r in data.get("degraded_sticky", []) if r in STICKY_REASONS),
                         notes=notes)


async def load_and_restore(p: "DecisionPipeline") -> RestoreReport | None:
    """None = no saved state (fresh account). Raises StateRestoreError when the saved state is unusable."""
    raw = p.journal.load_state_json()
    if raw is None:
        # fresh account, but the journal may already hold fills (after --reset-state, or a run that never saved):
        # continue the numbering, or the new account's fills would overwrite the old ones (specs/17 P1)
        top = p.journal.max_fill_seq(FILL_PREFIX)
        p.exchange.seed_fill_seq(top)
        if top:
            log.info("fresh paper account; fill ids continue after %s%08d", FILL_PREFIX, top)
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise StateRestoreError(f"trader_state is not valid JSON ({exc}); reset with --reset-state --confirm") from exc
    return await restore(p, data, min_fill_seq=p.journal.max_fill_seq(FILL_PREFIX))


def apply_restored_modes(p: "DecisionPipeline", report: RestoreReport | None) -> None:
    """After PREFLIGHT → running: re-enter the ladder mode and sticky DEGRADED causes the saved state implies."""
    if report is None:
        return
    now = p.clock.now()
    if p.risk.dd.tier is DrawdownTier.REDUCE_ONLY:
        p.mode.try_transition(Mode.REDUCE_ONLY, "restored: drawdown ≥ 10 % (operator ack required)")
    else:
        until = p.risk.daily.halted_until()
        if until is not None and now < until:
            p.mode.try_transition(Mode.PAUSED_DAILY, f"restored: daily loss pause until {until.isoformat()}")
    for reason in report.sticky:
        p.degrade(reason, "restored from saved state (operator review)")
    if report.unprotected:
        p.degrade("unprotected", "restored position(s) without a stop: " + ", ".join(report.unprotected))
