"""Gate 5 finding #1: a restart must not reset the L8 ladder or the paper account (02 §7.1 "Process restart").

On the Gate 5 build every restart rebuilt DrawdownMonitor / DailyLossMonitor / CooldownTracker / PaperExchange /
Portfolio from ``starting_equity``: a crash (systemd Restart=always) silently escaped REDUCE_ONLY, the daily-loss
pause, cooldowns and the entries cap, and dropped open positions with their stops. Paper fill ids also restarted at
``paper-00000001`` and, because the journal upserts fills by id, OVERWROTE earlier fills.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from specs.schemas import CostScenario, DrawdownTier, ExecutionMode, Mode, RiskLimits, StrategyConfig
from tests.conftest import T0, impl, make_decision, make_envelope

NOW = T0 + timedelta(seconds=1)


@dataclass
class World:
    journal: Any
    exchange: Any
    portfolio: Any
    risk: Any
    pipeline: Any
    mode: Any


async def _world(tmp_path: Path, *, starting: float = 10_000.0, symbols=("BTC", "ETH")) -> World:
    cfg, cb = impl("src.common.config"), impl("src.risk.circuit_breakers")
    eng, cal, ks = impl("src.risk.engine"), impl("src.risk.calibration"), impl("src.risk.kill_switch")
    costs_mod, clock_mod, jmod = impl("src.execution.costs"), impl("src.common.clock"), impl("src.common.journal")
    paper, pf, om = impl("src.execution.paper"), impl("src.execution.portfolio"), impl("src.execution.order_manager")
    mode_mod, loop, wake = impl("src.execution.mode"), impl("src.trader.loop"), impl("src.state.wakeup")
    from specs.schemas import WakeupConfig

    settings = cfg.load_settings({}, tmp_path)
    lim = RiskLimits()
    # a limit-entry spot profile whose take-profit clears the round trip, so cold-start entries are allowed
    prof = CostScenario(name="uk_spot_limit", venue_kind="spot", maker_bp=10, taker_bp=20, entry_liquidity="maker",
                        source_url="https://www.kraken.com/pro/fees", retrieved="2026-12-05")
    costs = costs_mod.CostModel(prof)
    clock = clock_mod.ReplayClock(NOW)
    journal = jmod.Journal(tmp_path / "journal.sqlite3")
    await journal.start()
    kill = ks.KillSwitch(tmp_path / "KILL_SWITCH")
    risk = eng.RiskEngine(lim, StrategyConfig(), settings, cal.Calibrator(None), kill, costs,
                          cb.DrawdownMonitor(lim, starting), cb.DailyLossMonitor(lim), cb.CooldownTracker(lim), clock)
    exchange = paper.PaperExchange(costs, clock, shorts_allowed=False, starting_equity=starting)
    portfolio = pf.Portfolio(starting, exit_cost_frac=costs.exit_cost_frac)
    mode = mode_mod.ModeController(ExecutionMode.PAPER, journal, clock)
    mode.transition(Mode.PREFLIGHT, "test")
    pipeline = loop.DecisionPipeline(
        symbols=list(symbols), reflex=None, risk=risk,
        orders=om.OrderManager(exchange, journal, clock, live_guard=None), exchange=exchange, portfolio=portfolio,
        journal=journal, mode=mode, clock=clock, wakeup=wake.WakeupFilter(WakeupConfig()),
        strategy=StrategyConfig(), kill_switch=kill, persist_state=True)
    return World(journal, exchange, portfolio, risk, pipeline, mode)


def _book(bid: float = 99.99, ask: float = 100.01, ts=T0):
    t = impl("src.state.types")
    return t.BookSnapshot("BTC", ts, ts, (t.BookLevel(bid, 500.0),), (t.BookLevel(ask, 500.0),))


async def _enter_long(w: World) -> Any:
    w.exchange.on_book(_book())
    auth = w.risk.authorize(make_decision(), make_envelope(), w.portfolio.view(), _book(), Mode.PAPER_RUNNING)
    assert type(auth).__name__ == "Authorization", auth
    await w.pipeline._execute(auth, make_decision())
    return auth


async def _restart(tmp_path: Path, old: World, **kw: Any):
    await old.journal.close()
    w = await _world(tmp_path, **kw)
    store = impl("src.trader.state_store")
    report = await store.load_and_restore(w.pipeline)
    return w, report


# ----------------------------------------------------------------------------- round trip
async def test_restart_restores_account_position_brackets_and_ladder(tmp_path: Path) -> None:
    w = await _world(tmp_path)
    w.mode.transition(Mode.PAPER_RUNNING, "test")
    auth = await _enter_long(w)
    w.risk.dd.update(11_000.0)
    w.risk.dd.update(10_400.0)                                    # 5.45 % below HWM → STEP_DOWN
    w.risk.daily.update(10_400.0, NOW)
    w.risk.cooldowns.on_trade_closed("ETH", -5.0, NOW)
    w.pipeline.persist()
    before = dict(cash=w.exchange.cash, equity=w.portfolio.view().equity,
                  orders=sorted((o.leg, o.trigger_px, o.limit_px) for o in w.exchange.open_orders()))

    w2, report = await _restart(tmp_path, w, starting=50_000.0)            # config change must NOT win
    assert report is not None and report.unprotected == ()
    assert w2.exchange.cash == pytest.approx(before["cash"])
    pos = (await w2.exchange.positions())[0]
    assert pos.symbol == "BTC" and pos.qty == pytest.approx(auth.qty)
    assert sorted((o.leg, o.trigger_px, o.limit_px) for o in w2.exchange.open_orders()) == before["orders"]
    assert w2.portfolio.view().equity == pytest.approx(before["equity"])
    assert w2.risk.dd.hwm == pytest.approx(11_000.0) and w2.risk.dd.tier is DrawdownTier.STEP_DOWN
    assert w2.risk.daily.day_start_equity == pytest.approx(10_400.0)
    assert w2.risk.cooldowns.blocked("ETH", NOW + timedelta(minutes=1))
    assert w2.risk.entries_today(NOW) == 1
    tr = w2.pipeline.open_trades["BTC"]
    assert tr.stop_px == pytest.approx(auth.stop_px) and tr.time_stop_ts == auth.time_stop_ts


async def test_restored_stop_still_protects_the_position(tmp_path: Path) -> None:
    w = await _world(tmp_path)
    w.mode.transition(Mode.PAPER_RUNNING, "test")
    auth = await _enter_long(w)
    w.pipeline.persist()
    w2, _ = await _restart(tmp_path, w)
    w2.exchange.on_book(_book(auth.stop_px * 0.99, auth.stop_px * 0.99 + 0.02, T0 + timedelta(minutes=10)))
    assert await w2.exchange.positions() == []                    # stop fired after the restart


# ----------------------------------------------------------------------------- modes after restore
async def test_restart_in_reduce_only_stays_reduce_only(tmp_path: Path) -> None:
    w = await _world(tmp_path)
    w.risk.dd.update(10_000.0)
    w.risk.dd.update(8_900.0)                                     # 11 % → REDUCE_ONLY
    w.pipeline.persist()
    w2, report = await _restart(tmp_path, w)
    w2.mode.transition(Mode.PAPER_RUNNING, "preflight ok")
    impl("src.trader.state_store").apply_restored_modes(w2.pipeline, report)
    assert w2.mode.mode is Mode.REDUCE_ONLY


async def test_restart_during_daily_pause_stays_paused(tmp_path: Path) -> None:
    w = await _world(tmp_path)
    w.risk.daily.update(10_000.0, NOW)
    assert w.risk.daily.update(9_650.0, NOW) is True               # 3.5 % daily loss → halted until 00:00
    w.pipeline.persist()
    w2, report = await _restart(tmp_path, w)
    w2.mode.transition(Mode.PAPER_RUNNING, "preflight ok")
    impl("src.trader.state_store").apply_restored_modes(w2.pipeline, report)
    assert w2.mode.mode is Mode.PAUSED_DAILY and w2.risk.daily.halted_until() is not None


async def test_unprotected_degrade_survives_restart(tmp_path: Path) -> None:
    w = await _world(tmp_path)
    w.mode.transition(Mode.PAPER_RUNNING, "test")
    w.pipeline.degrade("unprotected", "BTC flatten failed")
    w.pipeline.degrade("reflex", "fallbacks")
    w.pipeline.persist()
    w2, report = await _restart(tmp_path, w)
    w2.mode.transition(Mode.PAPER_RUNNING, "preflight ok")
    impl("src.trader.state_store").apply_restored_modes(w2.pipeline, report)
    assert w2.mode.mode is Mode.DEGRADED and w2.pipeline.degraded_reasons == {"unprotected"}


async def test_restored_position_without_a_stop_is_flagged_unprotected(tmp_path: Path) -> None:
    w = await _world(tmp_path)
    w.mode.transition(Mode.PAPER_RUNNING, "test")
    await _enter_long(w)
    for o in w.exchange.open_orders():
        await w.exchange.cancel(o.client_order_id)
    w.pipeline.persist()
    w2, report = await _restart(tmp_path, w)
    assert report.unprotected == ("BTC",)
    w2.mode.transition(Mode.PAPER_RUNNING, "preflight ok")
    impl("src.trader.state_store").apply_restored_modes(w2.pipeline, report)
    assert w2.mode.mode is Mode.DEGRADED and "unprotected" in w2.pipeline.degraded_reasons


# ----------------------------------------------------------------------------- refusals (fail closed)
async def test_recorded_halt_refuses_until_operator_reset(tmp_path: Path) -> None:
    store = impl("src.trader.state_store")
    w = await _world(tmp_path)
    w.risk.dd.update(10_000.0)
    w.risk.dd.update(8_400.0)                                     # 16 % → HALT
    w.pipeline.persist()
    with pytest.raises(store.StateRestoreError, match="reset"):
        await _restart(tmp_path, w)


async def test_position_in_an_unconfigured_symbol_refuses(tmp_path: Path) -> None:
    store = impl("src.trader.state_store")
    w = await _world(tmp_path)
    w.mode.transition(Mode.PAPER_RUNNING, "test")
    await _enter_long(w)
    w.pipeline.persist()
    with pytest.raises(store.StateRestoreError, match="BTC"):
        await _restart(tmp_path, w, symbols=("ETH",))


@pytest.mark.parametrize("payload", ["{not json", '{"version": 999}'])
async def test_corrupt_or_unknown_state_refuses(tmp_path: Path, payload: str) -> None:
    store = impl("src.trader.state_store")
    w = await _world(tmp_path)
    w.journal.db.execute("INSERT OR REPLACE INTO trader_state VALUES (1, ?, ?)", (T0.isoformat(), payload))
    with pytest.raises(store.StateRestoreError):
        await _restart(tmp_path, w)


async def test_no_saved_state_is_a_fresh_start(tmp_path: Path) -> None:
    w = await _world(tmp_path)
    w2, report = await _restart(tmp_path, w)
    assert report is None and w2.exchange.cash == pytest.approx(10_000.0)


# ----------------------------------------------------------------------------- journal integrity
async def test_fill_ids_never_collide_after_a_restart(tmp_path: Path) -> None:
    w = await _world(tmp_path)
    w.mode.transition(Mode.PAPER_RUNNING, "test")
    w.pipeline.persist()                                           # saved BEFORE the fills (crash window)
    w.pipeline.persist_state = False
    await _enter_long(w)
    n_before = w.journal.rows("SELECT COUNT(*) FROM fills")[0][0]
    ids_before = {r[0] for r in w.journal.rows("SELECT fill_id FROM fills")}
    w2, _ = await _restart(tmp_path, w)
    w2.mode.transition(Mode.PAPER_RUNNING, "test")
    await _enter_long(w2)
    ids_after = {r[0] for r in w2.journal.rows("SELECT fill_id FROM fills")}
    assert ids_before < ids_after and w2.journal.rows("SELECT COUNT(*) FROM fills")[0][0] > n_before


async def test_fills_persist_state_immediately(tmp_path: Path) -> None:
    w = await _world(tmp_path)
    w.mode.transition(Mode.PAPER_RUNNING, "test")
    assert w.journal.load_state() is None
    await _enter_long(w)
    assert w.journal.load_state()["exchange"]["positions"]["BTC"]["qty"] > 0


async def test_reset_state_archives_and_clears(tmp_path: Path) -> None:
    w = await _world(tmp_path)
    w.pipeline.persist()
    assert w.journal.reset_state(NOW) is True
    assert w.journal.load_state() is None
    assert w.journal.rows("SELECT COUNT(*) FROM trader_state_archive")[0][0] == 1
    assert w.journal.reset_state(NOW) is False


# ----------------------------------------------------------------------------- P1 (specs/17): fresh account
def _fill_rows(w: World) -> dict[str, str]:
    return {fid: raw for fid, raw in w.journal.rows("SELECT fill_id, json FROM fills")}


def _seq(fid: str) -> int:
    return int(fid.removeprefix("paper-"))


async def _fresh_restart_keeps_history(tmp_path: Path, w: World) -> tuple[World, dict[str, str]]:
    old = _fill_rows(w)
    assert old, "the scenario needs fills in the journal"
    w2, report = await _restart(tmp_path, w)
    assert report is None                                            # a fresh account: no saved state
    w2.mode.transition(Mode.PAPER_RUNNING, "test")
    await _enter_long(w2)
    after = _fill_rows(w2)
    new = set(after) - set(old)
    assert new, "the new account must add fill rows, not overwrite old ones"
    assert min(_seq(f) for f in new) == max(_seq(f) for f in old) + 1
    assert {f: after[f] for f in old} == old                        # every old row byte-identical
    return w2, old


async def test_fresh_start_after_reset_never_reuses_fill_ids(tmp_path: Path) -> None:
    w = await _world(tmp_path)
    w.mode.transition(Mode.PAPER_RUNNING, "test")
    await _enter_long(w)
    assert w.journal.reset_state(NOW) is True                        # operator reset (README step 7)
    await _fresh_restart_keeps_history(tmp_path, w)


async def test_fresh_start_after_a_run_that_never_saved_never_reuses_fill_ids(tmp_path: Path) -> None:
    w = await _world(tmp_path)
    w.mode.transition(Mode.PAPER_RUNNING, "test")
    w.pipeline.persist_state = False                                 # crash before the first state save
    await _enter_long(w)
    assert w.journal.load_state() is None
    await _fresh_restart_keeps_history(tmp_path, w)


async def test_fresh_start_logs_where_numbering_continues(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    w = await _world(tmp_path)
    w.mode.transition(Mode.PAPER_RUNNING, "test")
    await _enter_long(w)
    top = max(_seq(f) for f in _fill_rows(w))
    w.journal.reset_state(NOW)
    with caplog.at_level("INFO"):
        await _restart(tmp_path, w)
    assert f"fill ids continue after paper-{top:08d}" in caplog.text


async def test_fresh_start_on_an_empty_journal_starts_at_one(tmp_path: Path) -> None:
    w = await _world(tmp_path)
    w2, report = await _restart(tmp_path, w)
    assert report is None
    w2.mode.transition(Mode.PAPER_RUNNING, "test")
    await _enter_long(w2)
    assert min(_fill_rows(w2)) == "paper-00000001"
