"""Phase 5 brief item 4: async races. The feed loop and the 1 s heartbeat both drive the pipeline, so two symbols can
be between authorize() and position registration at once. With an adapter that yields (any network adapter), the
second authorization sized against a portfolio that did not yet include the first fill, breaching the gross cap.
The paper exchange never yields, which is why the Gate 4 suite could not see it."""

from __future__ import annotations

import asyncio
from pathlib import Path

from specs.schemas import Mode, RiskLimits
from tests.conftest import T0, decision_id, impl, make_decision, make_envelope
from tests.unit.test_restart_persistence import _world


def _book(symbol: str):
    t = impl("src.state.types")
    return t.BookSnapshot(symbol, T0, T0, (t.BookLevel(99.99, 500.0),), (t.BookLevel(100.01, 500.0),))


async def test_concurrent_decisions_cannot_breach_the_gross_cap(tmp_path: Path) -> None:
    w = await _world(tmp_path)
    w.mode.transition(Mode.PAPER_RUNNING, "test")
    w.risk.limits = RiskLimits(max_gross_notional_frac=0.15)          # gross cap 1 500 on 10 000 equity
    orig = w.exchange.submit

    async def yielding(order):                                         # behave like a network adapter
        await asyncio.sleep(0)
        return await orig(order)

    w.exchange.submit = yielding
    pairs = []
    for sym in ("BTC", "ETH"):
        w.exchange.on_book(_book(sym))
        env = make_envelope(symbol=sym)
        pairs.append((make_decision(symbol=sym, decision_id=decision_id(sym), snapshot_id=env.snapshot_id), env))
    await asyncio.gather(*(w.pipeline._handle_decision(d, e) for d, e in pairs))
    view = w.portfolio.view()
    assert len(view.positions) == 2, "both entries should trade (the second one smaller)"
    assert view.gross_notional <= 0.15 * 10_000 * 1.01, view.gross_notional
