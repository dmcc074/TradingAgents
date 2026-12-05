"""Local portfolio mirror built from fills; marked to market by the trader (02 §5.7)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Mapping

from specs.schemas import FillRecord, PositionRecord, PositionSide


@dataclass
class _Pos:
    qty: float = 0.0                 # signed: + long, − short
    avg_px: float = 0.0
    fees: float = 0.0                # fees paid on the open position (entry side), for trade P&L
    opened_ts: datetime | None = None
    stop_px: float | None = None
    tp_px: float | None = None


@dataclass(frozen=True)
class ClosedTrade:
    symbol: str
    side: PositionSide
    qty: float
    entry_px: float
    exit_px: float
    pnl: float                       # net of all fees
    opened_ts: datetime
    closed_ts: datetime


@dataclass(frozen=True)
class PortfolioView:
    equity: float
    cash: float
    positions: tuple[PositionRecord, ...]
    gross_notional: float
    marks: Mapping[str, float] = field(default_factory=dict)

    def position(self, symbol: str) -> PositionRecord | None:
        return next((p for p in self.positions if p.symbol == symbol), None)


class Portfolio:
    def __init__(self, starting_cash: float, *, exit_cost_frac: float = 0.0) -> None:
        """``exit_cost_frac`` (exit fee + slippage) makes ``equity`` the LIQUIDATION value the L8 ladder must see;
        marking at the mid alone understates drawdown and daily loss by the cost of getting out."""
        if starting_cash <= 0:
            raise ValueError("starting cash must be positive")
        if not 0.0 <= exit_cost_frac < 1.0:
            raise ValueError("exit_cost_frac must be in [0, 1)")
        self.exit_cost_frac = exit_cost_frac
        self.cash = float(starting_cash)
        self._pos: dict[str, _Pos] = {}
        self._marks: dict[str, float] = {}
        self.closed: list[ClosedTrade] = []

    def set_bracket(self, symbol: str, stop_px: float | None, tp_px: float | None) -> None:
        p = self._pos.get(symbol)
        if p is not None:
            p.stop_px, p.tp_px = stop_px, tp_px

    def apply_fill(self, fill: FillRecord) -> ClosedTrade | None:
        sgn = 1.0 if fill.side == "buy" else -1.0
        self.cash -= sgn * fill.qty * fill.price + fill.fee
        p = self._pos.setdefault(fill.symbol, _Pos())
        self._marks.setdefault(fill.symbol, fill.price)
        if p.qty == 0 or (p.qty > 0) == (sgn > 0):            # open / add
            new_qty = p.qty + sgn * fill.qty
            p.avg_px = (abs(p.qty) * p.avg_px + fill.qty * fill.price) / abs(new_qty)
            p.qty = new_qty
            p.fees += fill.fee
            p.opened_ts = p.opened_ts or fill.ts
            return None
        # reduce / close
        closing = min(fill.qty, abs(p.qty))
        side = PositionSide.LONG if p.qty > 0 else PositionSide.SHORT
        gross = (fill.price - p.avg_px) * closing * (1 if p.qty > 0 else -1)
        entry_fee_share = p.fees * closing / abs(p.qty)
        exit_fee_share = fill.fee * closing / fill.qty
        p.fees -= entry_fee_share
        p.qty += sgn * closing
        trade = ClosedTrade(fill.symbol, side, closing, p.avg_px, fill.price, gross - entry_fee_share - exit_fee_share,
                            p.opened_ts or fill.ts, fill.ts)
        if abs(p.qty) < 1e-12:
            del self._pos[fill.symbol]
            self.closed.append(trade)
            return trade
        self.closed.append(trade)
        return trade

    def export_state(self) -> dict[str, object]:
        return {
            "cash": self.cash, "marks": dict(sorted(self._marks.items())),
            "positions": {s: {"qty": p.qty, "avg_px": p.avg_px, "fees": p.fees,
                              "opened_ts": p.opened_ts.isoformat() if p.opened_ts else None,
                              "stop_px": p.stop_px, "tp_px": p.tp_px} for s, p in sorted(self._pos.items())},
        }

    def restore_state(self, d: Mapping[str, object]) -> None:
        if self._pos or self.closed:
            raise RuntimeError("restore_state needs a fresh Portfolio")
        self.cash = float(d["cash"])  # type: ignore[arg-type]
        self._marks = {str(k): float(v) for k, v in dict(d["marks"]).items()}  # type: ignore[call-overload]
        for sym, p in dict(d["positions"]).items():  # type: ignore[call-overload]
            self._pos[sym] = _Pos(float(p["qty"]), float(p["avg_px"]), float(p["fees"]),
                                  datetime.fromisoformat(p["opened_ts"]) if p["opened_ts"] else None,
                                  p["stop_px"], p["tp_px"])

    def mark(self, marks: Mapping[str, float], now: datetime | None = None) -> None:
        self._marks.update({k: v for k, v in marks.items() if v and v > 0})

    def view(self) -> PortfolioView:
        positions = []
        equity, gross = self.cash, 0.0
        for sym, p in sorted(self._pos.items()):
            mark = self._marks.get(sym, p.avg_px)
            equity += p.qty * mark - abs(p.qty) * mark * self.exit_cost_frac
            gross += abs(p.qty) * mark
            positions.append(PositionRecord(symbol=sym, side=PositionSide.LONG if p.qty > 0 else PositionSide.SHORT,
                                            qty=abs(p.qty), entry_px=p.avg_px, stop_px=p.stop_px, tp_px=p.tp_px,
                                            opened_ts=p.opened_ts))  # type: ignore[arg-type]
        return PortfolioView(equity=equity, cash=self.cash, positions=tuple(positions), gross_notional=gross,
                             marks=dict(self._marks))
