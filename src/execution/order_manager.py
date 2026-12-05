"""Idempotent order manager (L7): entry → exchange-side stop → take-profit. No stop → flatten immediately."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable
from uuid import UUID

from specs.schemas import Direction, EscalationEvent, PositionRecord, PositionSide, Severity
from src.common.clock import Clock
from src.common.errors import LiveGuardError, OrderRejected
from src.common.ids import client_order_id
from src.common.journal import Journal
from src.execution.payload import OrderPayload
from src.execution.protocol import ExchangeAdapter, OrderAck
from src.risk.authorization import Authorization

log = logging.getLogger("ta.execution")
_SUBMIT_ERRORS = (OrderRejected, TimeoutError, asyncio.TimeoutError, ConnectionError, OSError)


@dataclass(frozen=True)
class ExecutionReport:
    decision_id: UUID
    entry_filled: bool
    filled_qty: float
    avg_px: float | None
    stop_ok: bool
    tp_ok: bool
    flattened: bool
    detail: str = ""


class OrderManager:
    def __init__(self, adapter: ExchangeAdapter, journal: Journal, clock: Clock, *,
                 live_guard: Callable[[], Any] | None, stop_deadline_s: float = 2.0,
                 submit_timeout_s: float = 2.0) -> None:
        self.adapter = adapter
        self.journal = journal
        self.clock = clock
        self.live_guard = live_guard
        self.stop_deadline_s = stop_deadline_s
        self.submit_timeout_s = submit_timeout_s

    async def _submit(self, order: OrderPayload, timeout_s: float | None = None) -> OrderAck | None:
        try:
            ack = await asyncio.wait_for(self.adapter.submit(order), timeout=timeout_s or self.submit_timeout_s)
        except _SUBMIT_ERRORS as exc:
            log.warning("%s %s failed: %r", order.leg, order.client_order_id, exc)
            self.journal.record_order(order.client_order_id, order.decision_id, order.leg, "rejected",
                                      {**order.as_dict(), "error": repr(exc)})
            return None
        self.journal.record_order(order.client_order_id, order.decision_id, order.leg, ack.status,
                                  {**order.as_dict(), "filled_qty": ack.filled_qty, "avg_px": ack.avg_px})
        return None if ack.status == "rejected" else ack

    async def _protect(self, order: OrderPayload) -> bool:
        """Submit with one resubmit (same client_order_id), all within the stop deadline."""
        t_end = time.monotonic() + self.stop_deadline_s
        for _ in range(2):
            remaining = t_end - time.monotonic()
            if remaining <= 0:
                break
            if await self._submit(order, timeout_s=min(remaining, self.submit_timeout_s)) is not None:
                return True
        return False

    def _escalate(self, kind: str, auth: Authorization, detail: str) -> None:
        now = self.clock.now()
        self.journal.write(EscalationEvent(kind=kind, severity=Severity.CRITICAL, symbol=auth.symbol,
                                           decision_id=auth.decision_id, ts=now, detail=detail,
                                           dedupe_key=f"{kind}:{auth.symbol}"))  # type: ignore[arg-type]

    async def execute(self, auth: Authorization) -> ExecutionReport:
        if self.live_guard is not None:
            res = self.live_guard()
            if not res.ok:
                raise LiveGuardError("; ".join(res.reasons))
        entry = OrderPayload.entry(auth)
        ack = await self._submit(entry)
        if ack is None or ack.filled_qty <= 0:
            return ExecutionReport(auth.decision_id, False, 0.0, None, False, False, False, "entry not filled")
        qty, px = ack.filled_qty, ack.avg_px
        stop_ok = await self._protect(OrderPayload.protective(auth, "stop", qty=qty))
        if not stop_ok:
            flat = await self._flatten_entry(auth, qty, px)
            self._escalate("stop_missing", auth, "stop not confirmed within deadline → flattened" if flat
                           else "stop not confirmed AND flatten failed")
            return ExecutionReport(auth.decision_id, True, qty, px, False, False, flat, "stop placement failed")
        tp_ok = await self._protect(OrderPayload.protective(auth, "tp", qty=qty))
        if not tp_ok:
            # Flatten FIRST; the stop is cancelled only once the position is gone. Cancelling it first would leave
            # the position naked if the flatten then failed.
            flat = await self._flatten_entry(auth, qty, px)
            if flat:
                await self.adapter.cancel(client_order_id(auth.decision_id, "stop"))
            self._escalate("stop_missing", auth, "take-profit not placed → flattened (L7)" if flat
                           else "take-profit not placed AND flatten failed; stop left in place")
            return ExecutionReport(auth.decision_id, True, qty, px, True, False, flat, "tp placement failed")
        return ExecutionReport(auth.decision_id, True, qty, px, True, True, False)

    async def _flatten_entry(self, auth: Authorization, qty: float, px: float | None) -> bool:
        pos = PositionRecord(symbol=auth.symbol,
                             side=PositionSide.LONG if auth.side is Direction.LONG else PositionSide.SHORT,
                             qty=qty, entry_px=px or auth.entry_ref_px, stop_px=None, tp_px=None,
                             opened_ts=self.clock.now())
        exit_order = OrderPayload.reduce_only_exit(pos, "protective order missing",
                                                   client_order_id=client_order_id(auth.decision_id, "exit"),
                                                   decision_id=auth.decision_id)
        for _ in range(2):
            if await self._submit(exit_order) is not None:
                return True
        return False

    async def exit_position(self, position: PositionRecord, reason: str, *, decision_id: UUID | None = None,
                            tag: str = "exit") -> bool:
        """Reduce-only exit of one position (time stop, ladder flatten). Cancels its protective orders first."""
        await self.adapter.cancel_all(position.symbol)
        stamp = int(self.clock.now().timestamp())
        cid = (client_order_id(decision_id, "exit") if decision_id is not None
               else f"ta-{tag}-{position.symbol}-{stamp}")
        order = OrderPayload.reduce_only_exit(position, reason, client_order_id=cid, decision_id=decision_id)
        return await self._submit(order) is not None

    async def flatten_all(self, reason: str) -> None:
        for pos in await self.adapter.positions():
            await self.exit_position(pos, reason, tag="flatten")
