"""Exchange boundary (02 §5.7). PaperExchange is the reference implementation; no live adapter exists."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, AsyncIterator, Literal, Protocol, runtime_checkable

from specs.schemas import FillRecord, PositionRecord

if TYPE_CHECKING:
    from src.execution.payload import OrderPayload

AckStatus = Literal["accepted", "filled", "rejected", "cancelled", "open"]


@dataclass(frozen=True)
class OrderAck:
    client_order_id: str
    status: AckStatus
    filled_qty: float
    avg_px: float | None


OrderStatus = OrderAck


@dataclass(frozen=True)
class OpenOrder:
    client_order_id: str
    symbol: str
    leg: Literal["entry", "stop", "tp", "exit"]
    side: Literal["buy", "sell"]
    qty: float
    trigger_px: float | None
    limit_px: float | None
    reduce_only: bool


@runtime_checkable
class ExchangeAdapter(Protocol):
    async def submit(self, order: "OrderPayload") -> OrderAck: ...      # idempotent on client_order_id
    async def order_status(self, client_order_id: str) -> OrderStatus: ...
    async def cancel(self, client_order_id: str) -> None: ...
    async def cancel_all(self, symbol: str | None = None) -> None: ...
    async def positions(self) -> list[PositionRecord]: ...
    async def equity(self) -> float: ...
    def fills(self) -> AsyncIterator[FillRecord]: ...
