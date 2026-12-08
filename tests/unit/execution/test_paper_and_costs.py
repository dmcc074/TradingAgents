"""Paper fill model and cost model (L2, spec 01 §7). Written before the implementation was run against it."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from specs.schemas import CostScenario, Direction, PositionSide
from tests.conftest import T0, decision_id, impl

ROOT = Path(__file__).resolve().parents[3]


def _profile(name: str = "uk_spot_market", **over) -> CostScenario:
    base = dict(name=name, venue_kind="spot", maker_bp=40, taker_bp=80, entry_liquidity="taker",
                source_url="https://www.kraken.com/pro/fees", retrieved="2026-12-05")
    base.update(over)
    return CostScenario(**base)


# ----------------------------------------------------------------------------- costs
def test_fee_and_round_trip_for_uk_spot_market() -> None:
    cm = impl("src.execution.costs").CostModel(_profile())
    assert cm.fee(10_000.0, "taker") == pytest.approx(80.0)
    assert cm.round_trip_cost_frac(funding_8h_bp=5.0, horizon_s=3600) == pytest.approx((80 + 80 + 2) / 1e4)


def test_perp_round_trip_adds_positive_funding_only() -> None:
    # Phase 5: funding is side-aware; a LONG pays positive funding only (shorts: see tests/unit/test_phase5_audit.py)
    cm = impl("src.execution.costs").CostModel(
        _profile("perps", venue_kind="perp", maker_bp=2, taker_bp=5))
    L = Direction.LONG
    assert cm.round_trip_cost_frac(funding_8h_bp=8.0, horizon_s=3600, side=L) == pytest.approx((5 + 5 + 2 + 1) / 1e4)
    assert cm.round_trip_cost_frac(funding_8h_bp=-8.0, horizon_s=3600, side=L) == pytest.approx((5 + 5 + 2) / 1e4)


def test_repo_cost_profiles_load_and_are_sourced() -> None:
    profiles = impl("src.execution.costs").load_cost_profiles(ROOT / "config" / "cost_profiles.toml")
    assert set(profiles) == {"uk_spot_limit", "uk_spot_market", "perps"}
    assert profiles["uk_spot_market"].taker_bp == 80 and profiles["uk_spot_limit"].maker_bp == 40
    assert all(p.source_url.startswith("https://") and p.retrieved for p in profiles.values())


# ----------------------------------------------------------------------------- paper exchange
def _book(bid: float, ask: float, ts=T0):
    t = impl("src.state.types")
    return t.BookSnapshot("BTC", ts, ts, (t.BookLevel(bid, 5.0),), (t.BookLevel(ask, 5.0),))


def _trade(px: float, ts=T0):
    return impl("src.state.types").Trade("BTC", ts, ts, px, 0.1, "buy", "t1")


def _auth(stop_px: float = 99.0, tp_px: float = 102.0):
    from src.risk.engine import _issue  # the engine module is the sanctioned issuer; tests may borrow it

    return _issue(decision_id=decision_id(), symbol="BTC", side=Direction.LONG, qty=1.0, notional=100.0,
                  entry_ref_px=100.0, stop_px=stop_px, tp_px=tp_px, time_stop_ts=T0 + timedelta(hours=1),
                  risk_frac=0.005, issued_ts=T0)


def _paper(shorts: bool = False):
    costs, paper, clock = impl("src.execution.costs"), impl("src.execution.paper"), impl("src.common.clock")
    px = paper.PaperExchange(costs.CostModel(_profile()), clock.ReplayClock(T0), shorts_allowed=shorts,
                             starting_equity=10_000.0)
    px.on_book(_book(99.9, 100.1))
    return px


async def test_market_entry_fills_at_touch_plus_slippage_and_pays_taker_fee() -> None:
    payload = impl("src.execution.payload")
    px = _paper()
    ack = await px.submit(payload.OrderPayload.entry(_auth()))
    assert ack.status == "filled" and ack.avg_px == pytest.approx(100.1 * 1.0001)
    (fill,) = px.drain_fills()
    assert fill.fee == pytest.approx(ack.avg_px * 0.008) and fill.liquidity == "taker"


async def test_submit_is_idempotent_on_client_order_id() -> None:
    payload = impl("src.execution.payload")
    px = _paper()
    a = payload.OrderPayload.entry(_auth())
    await px.submit(a)
    await px.submit(a)
    assert len(px.drain_fills()) == 1


async def test_stop_triggers_on_bid_and_cancels_take_profit() -> None:
    payload = impl("src.execution.payload")
    px, auth = _paper(), _auth()
    await px.submit(payload.OrderPayload.entry(auth))
    await px.submit(payload.OrderPayload.protective(auth, "stop"))
    await px.submit(payload.OrderPayload.protective(auth, "tp"))
    px.drain_fills()
    px.on_book(_book(98.5, 98.7, T0 + timedelta(minutes=1)))          # gaps through the 99.0 trigger
    (fill,) = px.drain_fills()
    assert fill.side == "sell" and fill.price == pytest.approx(98.5 * 0.9999)   # fills at the touch, not the trigger
    assert await px.positions() == [] and px.open_orders() == []


async def test_take_profit_needs_a_trade_through_the_price() -> None:
    payload = impl("src.execution.payload")
    px, auth = _paper(), _auth()
    await px.submit(payload.OrderPayload.entry(auth))
    await px.submit(payload.OrderPayload.protective(auth, "stop"))
    await px.submit(payload.OrderPayload.protective(auth, "tp"))
    px.drain_fills()
    px.on_trade(_trade(102.0))                                           # touch only
    assert px.drain_fills() == []
    px.on_trade(_trade(102.01))                                          # through
    (fill,) = px.drain_fills()
    assert fill.price == pytest.approx(102.0) and px.open_orders() == []


async def test_spot_short_entry_is_rejected() -> None:
    payload, errors = impl("src.execution.payload"), impl("src.common.errors")
    px = _paper()
    from src.risk.engine import _issue

    short = _issue(decision_id=decision_id(), symbol="BTC", side=Direction.SHORT, qty=1.0, notional=100.0,
                   entry_ref_px=100.0, stop_px=101.0, tp_px=98.0, time_stop_ts=T0 + timedelta(hours=1),
                   risk_frac=0.005, issued_ts=T0)
    with pytest.raises(errors.OrderRejected):
        await px.submit(payload.OrderPayload.entry(short))


async def test_equity_is_cash_plus_marked_position() -> None:
    payload = impl("src.execution.payload")
    px = _paper()
    ack = await px.submit(payload.OrderPayload.entry(_auth()))
    fee = px.drain_fills()[0].fee
    px.on_book(_book(101.0, 101.2, T0 + timedelta(minutes=1)))
    assert await px.equity() == pytest.approx(10_000.0 - ack.avg_px - fee + 101.1)


# ----------------------------------------------------------------------------- portfolio
def test_portfolio_round_trip_pnl_is_net_of_both_fees() -> None:
    pf, s = impl("src.execution.portfolio"), impl("specs.schemas")
    p = pf.Portfolio(10_000.0)
    p.apply_fill(s.FillRecord(fill_id="1", client_order_id="a", symbol="BTC", side="buy", qty=1.0, price=100.0,
                              fee=0.8, liquidity="taker", ts=T0))
    assert p.view().positions[0].side is PositionSide.LONG
    closed = p.apply_fill(s.FillRecord(fill_id="2", client_order_id="b", symbol="BTC", side="sell", qty=1.0,
                                       price=102.0, fee=0.816, liquidity="taker", ts=T0 + timedelta(minutes=30)))
    assert closed is not None and closed.pnl == pytest.approx(2.0 - 0.8 - 0.816)
    assert p.view().positions == () and p.view().equity == pytest.approx(10_000.0 + closed.pnl)


# ----------------------------------------------------------------------------- reconcile
def test_reconcile_flags_unprotected_positions() -> None:
    rec, pf, s = impl("src.execution.reconcile"), impl("src.execution.portfolio"), impl("specs.schemas")
    pos = s.PositionRecord(symbol="BTC", side=PositionSide.LONG, qty=1.0, entry_px=100.0, stop_px=None, tp_px=None,
                           opened_ts=T0)
    view = pf.PortfolioView(equity=1.0, cash=1.0, positions=(pos,), gross_notional=100.0)
    r = rec.reconcile(view, [pos], [])
    assert not r.ok and r.unprotected == ("BTC",)


# ----------------------------------------------------------------------------- P1 (specs/17): fill-id seeding
async def test_seeded_exchange_continues_fill_numbering() -> None:
    payload = impl("src.execution.payload")
    px = _paper()
    px.seed_fill_seq(41)
    await px.submit(payload.OrderPayload.entry(_auth()))
    (fill,) = px.drain_fills()
    assert fill.fill_id == "paper-00000042"


def test_seed_never_lowers_the_counter() -> None:
    px = _paper()
    px.seed_fill_seq(10)
    px.seed_fill_seq(3)
    px.seed_fill_seq(0)
    assert px.export_state()["fill_seq"] == 10


def test_seed_rejects_a_negative_value() -> None:
    with pytest.raises(ValueError):
        _paper().seed_fill_seq(-1)


async def test_seed_refuses_an_exchange_that_has_traded() -> None:
    payload = impl("src.execution.payload")
    px = _paper()
    await px.submit(payload.OrderPayload.entry(_auth()))
    with pytest.raises(RuntimeError):
        px.seed_fill_seq(100)
