"""Paper exchange: the reference ExchangeAdapter (spec 01 §7, 02 §5.7).

Fill model (Phase 4; deviations from spec 01 §7 are listed in the Gate 4 report):
- Market orders fill IMMEDIATELY at the current causal top of book ± slippage (buy at ask·(1+s), sell at
  bid·(1−s)). Spec 01 models a 250 ms latency and walks the L2 book; this build fills the whole size at the touch.
  Our sizes are small next to top-of-book depth (gate G13 requires depth ≥ 5× notional).
- Entry fee follows the profile's ``entry_liquidity``; every exit (stop, TP, flatten) pays the profile's
  ``exit_liquidity`` fee (taker: conservative).
- Stops trigger on the top of book (sell stop: bid ≤ trigger) and fill at the touch, so gaps fill worse than the
  trigger. TP limits fill at the limit only when a trade prints THROUGH the price (not merely touches it).
- Stop and TP are one-cancels-other: when the position is flat, all resting orders for that symbol are cancelled.
- Spot accounting: cash moves by qty·price ± fee. Shorts are rejected unless ``shorts_allowed``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from specs.schemas import FillRecord, PositionRecord, PositionSide
from src.common.clock import Clock
from src.common.errors import OrderRejected
from src.execution.costs import CostModel
from src.execution.payload import OrderPayload
from src.execution.protocol import OpenOrder, OrderAck
from src.state.types import BookSnapshot, Trade


@dataclass
class _Pos:
    qty: float = 0.0          # signed
    avg_px: float = 0.0
    opened_ts: object = None


class PaperExchange:
    def __init__(self, costs: CostModel, clock: Clock, *, latency_ms: int = 250, slippage_bp: float | None = None,
                 shorts_allowed: bool, starting_equity: float) -> None:
        self.costs = costs
        self.clock = clock
        self.latency_ms = latency_ms           # recorded for reports; see module docstring
        self.slip = (costs.profile.slippage_bp if slippage_bp is None else slippage_bp) / 1e4
        self.shorts_allowed = shorts_allowed
        self.cash = float(starting_equity)
        self._pos: dict[str, _Pos] = {}
        self._top: dict[str, BookSnapshot] = {}
        self._resting: dict[str, tuple[OpenOrder, OrderPayload | None]] = {}   # payload None after a restore
        self._acks: dict[str, OrderAck] = {}
        self._fills: list[FillRecord] = []
        self._drained = 0
        self._n = 0
        self.fail_legs: set[str] = set()       # test seam: injected rejections (02 §10)

    # ------------------------------------------------------------------ restart state (02 §7.1)
    def export_state(self) -> dict[str, Any]:
        return {
            "cash": self.cash, "fill_seq": self._n,
            "positions": {s: {"qty": p.qty, "avg_px": p.avg_px,
                              "opened_ts": p.opened_ts.isoformat() if isinstance(p.opened_ts, datetime) else None}
                          for s, p in sorted(self._pos.items())},
            "resting": [asdict(oo) for oo, _ in self._resting.values()],
        }

    def seed_fill_seq(self, n: int) -> None:
        """Fresh account on a journal that already holds fills (specs/17 P1): continue fill numbering after ``n`` so
        fill ids are never reused (fills are keyed on fill_id). Only raises the counter, only on a fresh exchange."""
        if self._fills or self._pos or self._resting:
            raise RuntimeError("seed_fill_seq needs a fresh PaperExchange")
        if int(n) < 0:
            raise ValueError("fill sequence cannot be negative")
        self._n = max(self._n, int(n))

    def restore_state(self, d: dict[str, Any], *, min_fill_seq: int = 0) -> None:
        """Restore into a FRESH exchange. ``min_fill_seq`` (from the journal) keeps fill ids unique even if the
        saved state predates the last fills (crash window)."""
        if self._fills or self._pos or self._resting:
            raise RuntimeError("restore_state needs a fresh PaperExchange")
        self.cash = float(d["cash"])
        self._n = max(int(d["fill_seq"]), int(min_fill_seq))
        self._drained = 0
        for sym, p in d["positions"].items():
            ts = p.get("opened_ts")
            self._pos[sym] = _Pos(float(p["qty"]), float(p["avg_px"]), datetime.fromisoformat(ts) if ts else None)
        for o in d["resting"]:
            oo = OpenOrder(**o)
            self._resting[oo.client_order_id] = (oo, None)
            self._acks[oo.client_order_id] = OrderAck(oo.client_order_id, "accepted", 0.0, None)

    # ------------------------------------------------------------------ market data
    def on_book(self, snap: BookSnapshot) -> None:
        if not snap.bids or not snap.asks:
            return
        last = self._top.get(snap.symbol)
        if last is not None and snap.event_ts < last.event_ts:
            return
        self._top[snap.symbol] = snap
        for cid, (oo, _) in list(self._resting.items()):
            if oo.symbol != snap.symbol or oo.leg != "stop" or cid not in self._resting:
                continue
            bid, ask = snap.bids[0].price, snap.asks[0].price
            triggered = (oo.side == "sell" and bid <= oo.trigger_px) or (oo.side == "buy" and ask >= oo.trigger_px)
            if triggered:
                px = bid * (1 - self.slip) if oo.side == "sell" else ask * (1 + self.slip)
                self._fill_resting(cid, px)

    def on_trade(self, t: Trade) -> None:
        for cid, (oo, _) in list(self._resting.items()):
            if oo.symbol != t.symbol or oo.leg != "tp" or cid not in self._resting:
                continue
            through = (oo.side == "sell" and t.price > oo.limit_px) or (oo.side == "buy" and t.price < oo.limit_px)
            if through:
                self._fill_resting(cid, oo.limit_px)

    # ------------------------------------------------------------------ internals
    def _position_qty(self, symbol: str) -> float:
        p = self._pos.get(symbol)
        return p.qty if p else 0.0

    def _record_fill(self, order_cid: str, symbol: str, side: str, qty: float, px: float, liquidity: str) -> FillRecord:
        self._n += 1
        fee = self.costs.fee(qty * px, liquidity)  # type: ignore[arg-type]
        fill = FillRecord(fill_id=f"paper-{self._n:08d}", client_order_id=order_cid, symbol=symbol, side=side,
                          qty=qty, price=px, fee=fee, liquidity=liquidity, ts=self.clock.now())  # type: ignore[arg-type]
        sgn = 1.0 if side == "buy" else -1.0
        self.cash -= sgn * qty * px + fee
        p = self._pos.setdefault(symbol, _Pos())
        if p.qty == 0 or (p.qty > 0) == (sgn > 0):
            new = p.qty + sgn * qty
            p.avg_px = (abs(p.qty) * p.avg_px + qty * px) / abs(new)
            p.qty = new
            p.opened_ts = p.opened_ts or fill.ts
        else:
            p.qty += sgn * qty
            if abs(p.qty) < 1e-12:
                del self._pos[symbol]
                self._cancel_symbol(symbol)                    # OCO: flat → nothing protective remains
        self._fills.append(fill)
        return fill

    def _fill_resting(self, cid: str, px: float) -> None:
        oo, _ = self._resting.pop(cid)
        qty = min(oo.qty, abs(self._position_qty(oo.symbol)))
        if qty <= 0:
            self._acks[cid] = OrderAck(cid, "cancelled", 0.0, None)
            return
        self._record_fill(cid, oo.symbol, oo.side, qty, px, self.costs.profile.exit_liquidity)
        self._acks[cid] = OrderAck(cid, "filled", qty, px)

    def _cancel_symbol(self, symbol: str) -> None:
        for cid, (oo, _) in list(self._resting.items()):
            if oo.symbol == symbol:
                del self._resting[cid]
                self._acks[cid] = OrderAck(cid, "cancelled", 0.0, None)

    # ------------------------------------------------------------------ ExchangeAdapter
    async def submit(self, order: OrderPayload) -> OrderAck:
        cid = order.client_order_id
        prev = self._acks.get(cid)
        if prev is not None and prev.status != "rejected":
            return prev                                        # idempotent on client_order_id
        if order.leg in self.fail_legs:
            self._acks[cid] = OrderAck(cid, "rejected", 0.0, None)
            raise OrderRejected(f"injected rejection for {order.leg}")
        pos = self._position_qty(order.symbol)
        closing = (order.side == "sell" and pos > 0) or (order.side == "buy" and pos < 0)
        if order.reduce_only and not closing:
            self._acks[cid] = OrderAck(cid, "rejected", 0.0, None)
            raise OrderRejected("reduce-only order without an open position to reduce")
        if not order.reduce_only and order.side == "sell" and pos <= 0 and not self.shorts_allowed:
            self._acks[cid] = OrderAck(cid, "rejected", 0.0, None)
            raise OrderRejected("shorts are not allowed on this profile (L1)")
        if order.order_type == "market":
            top = self._top.get(order.symbol)
            if top is None:
                self._acks[cid] = OrderAck(cid, "rejected", 0.0, None)
                raise OrderRejected("no book for symbol")
            qty = min(order.qty, abs(pos)) if order.reduce_only else order.qty
            px = top.asks[0].price * (1 + self.slip) if order.side == "buy" else top.bids[0].price * (1 - self.slip)
            liq = self.costs.profile.entry_liquidity if order.leg == "entry" else self.costs.profile.exit_liquidity
            self._record_fill(cid, order.symbol, order.side, qty, px, liq)
            ack = OrderAck(cid, "filled", qty, px)
            self._acks[cid] = ack
            return ack
        oo = OpenOrder(client_order_id=cid, symbol=order.symbol, leg=order.leg, side=order.side, qty=order.qty,
                       trigger_px=order.trigger_px, limit_px=order.limit_px, reduce_only=order.reduce_only)
        self._resting[cid] = (oo, order)
        ack = OrderAck(cid, "accepted", 0.0, None)
        self._acks[cid] = ack
        top = self._top.get(order.symbol)
        if top is not None and order.leg == "stop":
            self.on_book(top)                                  # already through the trigger → fill now
        return self._acks[cid] if self._acks[cid].status == "filled" else ack

    async def order_status(self, client_order_id: str) -> OrderAck:
        return self._acks.get(client_order_id, OrderAck(client_order_id, "rejected", 0.0, None))

    async def cancel(self, client_order_id: str) -> None:
        if client_order_id in self._resting:
            del self._resting[client_order_id]
            self._acks[client_order_id] = OrderAck(client_order_id, "cancelled", 0.0, None)

    async def cancel_all(self, symbol: str | None = None) -> None:
        for cid, (oo, _) in list(self._resting.items()):
            if symbol is None or oo.symbol == symbol:
                await self.cancel(cid)

    async def positions(self) -> list[PositionRecord]:
        out = []
        for sym, p in sorted(self._pos.items()):
            stop = next((o.trigger_px for o, _ in self._resting.values() if o.symbol == sym and o.leg == "stop"), None)
            tp = next((o.limit_px for o, _ in self._resting.values() if o.symbol == sym and o.leg == "tp"), None)
            out.append(PositionRecord(symbol=sym, side=PositionSide.LONG if p.qty > 0 else PositionSide.SHORT,
                                      qty=abs(p.qty), entry_px=p.avg_px, stop_px=stop, tp_px=tp,
                                      opened_ts=p.opened_ts))  # type: ignore[arg-type]
        return out

    def top(self, symbol: str) -> BookSnapshot | None:
        return self._top.get(symbol)

    def open_orders(self) -> list[OpenOrder]:
        return [oo for oo, _ in self._resting.values()]

    async def equity(self) -> float:
        eq = self.cash
        for sym, p in self._pos.items():
            top = self._top.get(sym)
            eq += p.qty * (top.mid if top is not None and top.mid else p.avg_px)
        return eq

    def drain_fills(self) -> list[FillRecord]:
        new = self._fills[self._drained:]
        self._drained = len(self._fills)
        return new

    async def fills(self) -> AsyncIterator[FillRecord]:
        for f in self.drain_fills():
            yield f
