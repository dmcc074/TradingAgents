"""RED: every entry carries a Python-computed stop-loss and take-profit (02 L7; spec 01 §2.3).

Covers: bracket math, non-forgeable Authorization with validated sides, OrderPayload only from Authorization,
OrderManager always places entry → stop → TP, and flattens when the stop cannot be placed.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from specs.schemas import Direction, StrategyConfig
from tests.conftest import T0, decision_id, impl

ROOT = Path(__file__).resolve().parents[3]


# ----------------------------------------------------------------------------- bracket math (risk/brackets.py)
def test_long_bracket_from_atr() -> None:
    br = impl("src.risk.brackets").compute_bracket(Direction.LONG, 100.0, 28.0, StrategyConfig())
    assert br.stop_frac == pytest.approx(0.0042) and br.tp_frac == pytest.approx(0.0084)
    assert br.stop_px == pytest.approx(99.58) and br.tp_px == pytest.approx(100.84)


def test_short_bracket_is_mirrored() -> None:
    br = impl("src.risk.brackets").compute_bracket(Direction.SHORT, 100.0, 28.0, StrategyConfig())
    assert br.stop_px == pytest.approx(100.42) and br.tp_px == pytest.approx(99.16)


@pytest.mark.parametrize(("atr_bp", "stop_bp"), [(10.0, 25.0), (200.0, 250.0), (100.0, 150.0)])
def test_stop_distance_is_clipped(atr_bp: float, stop_bp: float) -> None:
    br = impl("src.risk.brackets").compute_bracket(Direction.LONG, 100.0, atr_bp, StrategyConfig())
    assert br.stop_frac == pytest.approx(stop_bp / 1e4) and br.tp_frac == pytest.approx(2 * stop_bp / 1e4)


def test_flat_has_no_bracket() -> None:
    with pytest.raises(ValueError):
        impl("src.risk.brackets").compute_bracket(Direction.FLAT, 100.0, 28.0, StrategyConfig())


# ----------------------------------------------------------------------------- Authorization (risk/authorization.py)
def _auth(**over: Any):
    a = impl("src.risk.authorization")
    fields: dict[str, Any] = dict(decision_id=decision_id(), symbol="BTC", side=Direction.LONG, qty=1.0, notional=100.0,
                                  entry_ref_px=100.0, stop_px=99.58, tp_px=100.84,
                                  time_stop_ts=T0 + timedelta(hours=1), risk_frac=0.005, issued_ts=T0)
    fields.update(over)
    return a._issue(**fields)


def test_authorization_cannot_be_constructed_directly() -> None:
    a = impl("src.risk.authorization")
    with pytest.raises(TypeError):
        a.Authorization(decision_id=decision_id(), symbol="BTC", side=Direction.LONG, qty=1.0, notional=100.0,
                        entry_ref_px=100.0, stop_px=99.58, tp_px=100.84, time_stop_ts=T0, risk_frac=0.005,
                        issued_ts=T0)


@pytest.mark.parametrize(
    "over",
    [{"stop_px": 100.5}, {"tp_px": 99.0}, {"stop_px": None}, {"tp_px": None},
     {"side": Direction.SHORT, "stop_px": 99.0, "tp_px": 101.0}, {"side": Direction.FLAT}],
)
def test_authorization_requires_stop_and_tp_on_the_correct_sides(over: dict) -> None:
    with pytest.raises((ValueError, TypeError)):
        _auth(**over)


def test_only_the_risk_engine_may_issue_authorizations() -> None:
    impl("src.risk.engine")
    offenders = []
    for path in (ROOT / "src").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and any(n.name == "_issue" for n in node.names):
                offenders.append(path.relative_to(ROOT).as_posix())
    assert offenders == ["src/risk/engine.py"]


def test_order_payload_only_from_authorization() -> None:
    payload = impl("src.execution.payload")
    with pytest.raises(TypeError):
        payload.OrderPayload(client_order_id="x", symbol="BTC", leg="entry", side="buy", qty=1.0,
                             order_type="market", limit_px=None, trigger_px=None, reduce_only=False)


# ----------------------------------------------------------------------------- OrderManager (execution/order_manager.py)
@dataclass
class FakeAdapter:
    reject_legs: set[str] = field(default_factory=set)
    submitted: list[Any] = field(default_factory=list)

    async def submit(self, order: Any) -> Any:
        protocol, errors = impl("src.execution.protocol"), impl("src.common.errors")
        self.submitted.append(order)
        if order.leg in self.reject_legs:
            raise errors.OrderRejected(f"{order.leg} rejected")
        status = "filled" if order.leg in ("entry", "exit") else "accepted"
        return protocol.OrderAck(client_order_id=order.client_order_id, status=status,
                                 filled_qty=order.qty if status == "filled" else 0.0,
                                 avg_px=100.0 if status == "filled" else None)

    async def order_status(self, client_order_id: str) -> Any:
        protocol = impl("src.execution.protocol")
        return protocol.OrderAck(client_order_id=client_order_id, status="rejected", filled_qty=0.0, avg_px=None)

    async def cancel(self, client_order_id: str) -> None: ...
    async def cancel_all(self, symbol: str | None = None) -> None: ...
    async def positions(self) -> list: return []
    async def equity(self) -> float: return 10_000.0

    async def fills(self):  # pragma: no cover - not used here
        if False:
            yield None


async def _manager(adapter: FakeAdapter, tmp_path: Path):
    om, journal_mod, clock = impl("src.execution.order_manager"), impl("src.common.journal"), impl("src.common.clock")
    j = journal_mod.Journal(tmp_path / "journal.sqlite3")
    await j.start()
    return om.OrderManager(adapter, j, clock.ReplayClock(T0), live_guard=None)


async def test_entry_is_always_followed_by_stop_and_take_profit(tmp_path: Path) -> None:
    adapter = FakeAdapter()
    report = await (await _manager(adapter, tmp_path)).execute(_auth())
    legs = [o.leg for o in adapter.submitted]
    assert legs == ["entry", "stop", "tp"]
    entry, stop, tp = adapter.submitted
    assert (entry.side, stop.side, tp.side) == ("buy", "sell", "sell")
    assert stop.trigger_px == pytest.approx(99.58) and stop.reduce_only and stop.order_type == "stop_market"
    assert tp.limit_px == pytest.approx(100.84) and tp.reduce_only
    assert report.entry_filled and report.stop_ok and report.tp_ok and not report.flattened


async def test_failed_stop_placement_flattens_immediately(tmp_path: Path) -> None:
    adapter = FakeAdapter(reject_legs={"stop"})
    report = await (await _manager(adapter, tmp_path)).execute(_auth())
    legs = [o.leg for o in adapter.submitted]
    assert legs.count("stop") == 2                       # one resubmit, same client_order_id
    assert len({o.client_order_id for o in adapter.submitted if o.leg == "stop"}) == 1
    assert legs[-1] == "exit" and adapter.submitted[-1].reduce_only
    assert report.flattened and not report.stop_ok


async def test_client_order_ids_are_deterministic(tmp_path: Path) -> None:
    a1, a2 = FakeAdapter(), FakeAdapter()
    await (await _manager(a1, tmp_path / "a")).execute(_auth())
    await (await _manager(a2, tmp_path / "b")).execute(_auth())
    assert [o.client_order_id for o in a1.submitted] == [o.client_order_id for o in a2.submitted]
