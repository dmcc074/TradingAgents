"""Order payloads: constructible ONLY from an Authorization (entry/protective) or an open position (exit)."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from specs.schemas import Direction, PositionRecord, PositionSide
from src.common.ids import client_order_id as _cid
from src.risk.authorization import Authorization

_TOKEN = object()
_FIELDS = ("client_order_id", "symbol", "leg", "side", "qty", "order_type", "limit_px", "trigger_px", "reduce_only",
           "decision_id")

Leg = Literal["entry", "stop", "tp", "exit"]
OrderType = Literal["market", "stop_market", "limit"]


class OrderPayload:
    __slots__ = _FIELDS
    client_order_id: str
    symbol: str
    leg: Leg
    side: Literal["buy", "sell"]
    qty: float
    order_type: OrderType
    limit_px: float | None
    trigger_px: float | None
    reduce_only: bool
    decision_id: UUID | None

    def __init__(self, *args: Any, _token: object = None, **fields: Any) -> None:
        if _token is not _TOKEN or args:
            raise TypeError("OrderPayload is built only via OrderPayload.entry/protective/reduce_only_exit")
        for k in _FIELDS:
            object.__setattr__(self, k, fields.get(k))
        if not (isinstance(self.qty, float) and self.qty > 0):
            raise ValueError("qty must be a positive float")

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("OrderPayload is immutable")

    def as_dict(self) -> dict[str, Any]:
        return {k: (str(getattr(self, k)) if k == "decision_id" and getattr(self, k) else getattr(self, k))
                for k in _FIELDS}

    def __repr__(self) -> str:
        return f"OrderPayload({self.as_dict()})"

    # ------------------------------------------------------------------ factories
    @classmethod
    def entry(cls, auth: Authorization) -> "OrderPayload":
        if not isinstance(auth, Authorization):
            raise TypeError("entry requires an Authorization")
        return cls(_token=_TOKEN, client_order_id=_cid(auth.decision_id, "entry"), symbol=auth.symbol, leg="entry",
                   side="buy" if auth.side is Direction.LONG else "sell", qty=float(auth.qty), order_type="market",
                   limit_px=None, trigger_px=None, reduce_only=False, decision_id=auth.decision_id)

    @classmethod
    def protective(cls, auth: Authorization, leg: Literal["stop", "tp"], *, qty: float | None = None) -> "OrderPayload":
        if not isinstance(auth, Authorization):
            raise TypeError("protective orders require an Authorization")
        if leg not in ("stop", "tp"):
            raise ValueError("leg must be 'stop' or 'tp'")
        side = "sell" if auth.side is Direction.LONG else "buy"
        return cls(_token=_TOKEN, client_order_id=_cid(auth.decision_id, leg), symbol=auth.symbol, leg=leg, side=side,
                   qty=float(qty if qty is not None else auth.qty),
                   order_type="stop_market" if leg == "stop" else "limit",
                   limit_px=auth.tp_px if leg == "tp" else None, trigger_px=auth.stop_px if leg == "stop" else None,
                   reduce_only=True, decision_id=auth.decision_id)

    @classmethod
    def reduce_only_exit(cls, position: PositionRecord, reason: str, *, client_order_id: str,
                         decision_id: UUID | None = None) -> "OrderPayload":
        if not isinstance(position, PositionRecord) or position.side is PositionSide.FLAT or position.qty <= 0:
            raise ValueError("exit requires an open position")
        return cls(_token=_TOKEN, client_order_id=client_order_id, symbol=position.symbol, leg="exit",
                   side="sell" if position.side is PositionSide.LONG else "buy", qty=float(position.qty),
                   order_type="market", limit_px=None, trigger_px=None, reduce_only=True, decision_id=decision_id)
