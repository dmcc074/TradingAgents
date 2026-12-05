"""Non-forgeable trade authorization carrying the Python-computed bracket (L7, 02 §5.6).

Only ``risk/engine.py`` imports ``_issue`` (test-enforced). Direct construction raises TypeError, so no other
code path can produce an order payload without passing the gates.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any
from uuid import UUID

from specs.schemas import Direction

_TOKEN = object()
_FIELDS = ("decision_id", "symbol", "side", "qty", "notional", "entry_ref_px", "stop_px", "tp_px", "time_stop_ts",
           "risk_frac", "issued_ts")


class Authorization:
    __slots__ = _FIELDS
    decision_id: UUID
    symbol: str
    side: Direction
    qty: float
    notional: float
    entry_ref_px: float
    stop_px: float
    tp_px: float
    time_stop_ts: datetime
    risk_frac: float
    issued_ts: datetime

    def __init__(self, *args: Any, _token: object = None, **fields: Any) -> None:
        if _token is not _TOKEN or args:
            raise TypeError("Authorization can only be issued by the RiskEngine")
        missing = set(_FIELDS) - set(fields)
        extra = set(fields) - set(_FIELDS)
        if missing or extra:
            raise TypeError(f"Authorization fields: missing {sorted(missing)}, unexpected {sorted(extra)}")
        _validate(fields)
        for k in _FIELDS:
            object.__setattr__(self, k, fields[k])

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("Authorization is immutable")

    def __repr__(self) -> str:
        return (f"Authorization({self.symbol} {self.side.value} qty={self.qty} entry≈{self.entry_ref_px} "
                f"stop={self.stop_px} tp={self.tp_px} risk={self.risk_frac:.4%})")


def _num(v: Any, name: str) -> float:
    if v is None:
        raise TypeError(f"{name} is required")
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return float(v)


def _validate(f: dict[str, Any]) -> None:
    side = f["side"]
    if not isinstance(side, Direction) or side is Direction.FLAT:
        raise ValueError("side must be LONG or SHORT")
    entry, stop, tp = _num(f["entry_ref_px"], "entry_ref_px"), _num(f["stop_px"], "stop_px"), _num(f["tp_px"], "tp_px")
    _num(f["qty"], "qty")
    _num(f["notional"], "notional")
    rf = f["risk_frac"]
    if not isinstance(rf, (int, float)) or not 0 < rf <= 0.01:
        raise ValueError("risk_frac must be in (0, 1 %]")
    if side is Direction.LONG and not stop < entry < tp:
        raise ValueError("LONG requires stop < entry < tp")
    if side is Direction.SHORT and not tp < entry < stop:
        raise ValueError("SHORT requires tp < entry < stop")
    if f["time_stop_ts"] < f["issued_ts"]:
        raise ValueError("time_stop_ts must not precede issued_ts")


def _issue(**fields: Any) -> Authorization:
    return Authorization(_token=_TOKEN, **fields)
