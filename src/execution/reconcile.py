"""Local vs. venue reconciliation (02 §7). Any mismatch, or a position without a live stop, is not OK."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from specs.schemas import PositionRecord
from src.execution.portfolio import PortfolioView
from src.execution.protocol import OpenOrder

QTY_TOL = 1e-9


@dataclass(frozen=True)
class ReconcileResult:
    ok: bool
    mismatches: tuple[str, ...]
    unprotected: tuple[str, ...]


def reconcile(local: PortfolioView, remote_positions: Sequence[PositionRecord],
              remote_open_orders: Sequence[OpenOrder]) -> ReconcileResult:
    lp = {p.symbol: p for p in local.positions}
    rp = {p.symbol: p for p in remote_positions}
    mismatches = []
    for sym in sorted(set(lp) | set(rp)):
        a, b = lp.get(sym), rp.get(sym)
        if a is None or b is None:
            mismatches.append(f"{sym}: local={'-' if a is None else a.qty} remote={'-' if b is None else b.qty}")
        elif a.side is not b.side or abs(a.qty - b.qty) > QTY_TOL * max(1.0, a.qty):
            mismatches.append(f"{sym}: local {a.side.value} {a.qty} vs remote {b.side.value} {b.qty}")
    stops = {o.symbol for o in remote_open_orders if o.leg == "stop" and o.reduce_only}
    unprotected = tuple(sorted(s for s in rp if s not in stops))
    return ReconcileResult(ok=not mismatches and not unprotected, mismatches=tuple(mismatches),
                           unprotected=unprotected)
