"""Read-only monitoring dashboard (src/dashboard): read-only access, empty-state resilience, exact aggregation.

The fixtures write a real journal with the trader's own writer (src.common.journal.Journal), then read it back
through the dashboard, which only ever opens it with SQLite mode=ro.
"""

from __future__ import annotations

import ast
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from specs.schemas import AbstainReason, EscalationEvent, FillRecord, Mode, ModeTransition, Severity
from tests.conftest import make_decision, make_fallback, make_raw

ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
DAY0 = datetime(2026, 12, 5, tzinfo=UTC)
START = 10_000.0
FORBIDDEN = ("src.execution", "src.trader", "src.risk", "src.reflex", "src.state", "src.backtest", "src.recorder",
             "src.marketdata", "typesafe_sdk", "pandas", "matplotlib", "numpy")


# ----------------------------------------------------------------------------- fixtures / builders
def _modules():
    from src.dashboard import app, reader

    return app, reader


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A throwaway project root with the real config files and no data yet."""
    (tmp_path / "config").mkdir()
    for name in ("risk_limits.toml", "trader.toml", "cost_profiles.toml"):
        shutil.copy(ROOT / "config" / name, tmp_path / "config" / name)
    return tmp_path


ENV = {"TA_DATA_DIR": "data", "KILL_SWITCH_PATH": "KILL_SWITCH", "TA_COST_PROFILE": "uk_spot_market"}


def make_reader(root: Path, env: dict[str, str] | None = None):
    _, reader = _modules()
    cfg = reader.load_config({**ENV, **(env or {})}, root)
    return reader.DashboardReader(cfg, clock=lambda: NOW)


def open_journal(root: Path):
    from src.common.journal import Journal

    j = Journal(root / "data" / "journal.sqlite3")
    j.start_sync()
    return j


def fill(j, fid: int, cid: str, sym: str, side: str, qty: float, px: float, ts: datetime,
         liq: str = "taker") -> None:
    j.write(FillRecord(fill_id=f"paper-{fid:08d}", client_order_id=cid, symbol=sym, side=side, qty=qty, price=px,
                       fee=round(qty * px * 0.008, 10), liquidity=liq, ts=ts))


def order(j, cid: str, did, sym: str, leg: str, side: str, qty: float, *, trigger: float | None = None,
          limit: float | None = None) -> None:
    j.record_order(cid, did, leg, "filled", {"client_order_id": cid, "symbol": sym, "leg": leg, "side": side,
                                             "qty": qty, "trigger_px": trigger, "limit_px": limit,
                                             "decision_id": str(did) if did else None})


def write_three_trades(j) -> dict[str, Any]:
    """T1 BTC long → TP (win), T2 ETH short → stop (loss), T3 BTC long → two partial exits (loss).

    Taker fee 0.8 % of notional on every fill (TP is maker-priced at the limit, fee kept at 0.8 % for simple maths).
      T1: buy 0.1 @ 50 000 (fee 40), sell 0.1 @ 51 000 (fee 40.8)       gross +100   net  +19.20
      T2: sell 1 @ 3 000 (fee 24), buy 1 @ 3 060 (fee 24.48)             gross  −60   net −108.48
      T3: buy 0.2 @ 50 000 (fee 80), sell 0.1 @ 50 500 (40.4), 0.1 @ 50 250 (40.2)  gross +75  net −85.60
    """
    d1, d2, d3 = uuid4(), uuid4(), uuid4()
    t = DAY0 + timedelta(hours=1)
    j.write(make_decision(decision_id=d1, symbol="BTC", as_of_ts=t, decision_ts=t, setup_quality=3))
    order(j, "c1e", d1, "BTC", "entry", "buy", 0.1)
    order(j, "c1s", d1, "BTC", "stop", "sell", 0.1, trigger=49_500.0)
    order(j, "c1t", d1, "BTC", "tp", "sell", 0.1, limit=51_000.0)
    fill(j, 1, "c1e", "BTC", "buy", 0.1, 50_000.0, t + timedelta(seconds=1))
    fill(j, 2, "c1t", "BTC", "sell", 0.1, 51_000.0, t + timedelta(minutes=30), liq="maker")

    t = DAY0 + timedelta(hours=2)
    j.write(make_decision(decision_id=d2, symbol="ETH", as_of_ts=t, decision_ts=t, setup_quality=2,
                          raw=make_raw(disagreement=0.4, consensus=0.8)))
    order(j, "c2e", d2, "ETH", "entry", "sell", 1.0)
    order(j, "c2s", d2, "ETH", "stop", "buy", 1.0, trigger=3_060.0)
    order(j, "c2t", d2, "ETH", "tp", "buy", 1.0, limit=2_900.0)
    fill(j, 3, "c2e", "ETH", "sell", 1.0, 3_000.0, t + timedelta(seconds=1))
    fill(j, 4, "c2s", "ETH", "buy", 1.0, 3_060.0, t + timedelta(minutes=20))

    t = DAY0 + timedelta(hours=3)
    j.write(make_decision(decision_id=d3, symbol="BTC", as_of_ts=t, decision_ts=t, setup_quality=2,
                          raw=make_raw(disagreement=0.2, consensus=0.8)))
    order(j, "c3e", d3, "BTC", "entry", "buy", 0.2)
    order(j, "c3s", d3, "BTC", "stop", "sell", 0.2, trigger=49_000.0)
    order(j, "c3t", d3, "BTC", "tp", "sell", 0.2, limit=52_000.0)
    order(j, "c3x1", None, "BTC", "exit", "sell", 0.1)
    order(j, "c3x2", None, "BTC", "exit", "sell", 0.1)
    fill(j, 5, "c3e", "BTC", "buy", 0.2, 50_000.0, t + timedelta(seconds=1))
    fill(j, 6, "c3x1", "BTC", "sell", 0.1, 50_500.0, t + timedelta(minutes=10))
    fill(j, 7, "c3x2", "BTC", "sell", 0.1, 50_250.0, t + timedelta(minutes=40))
    return {"d1": d1, "d2": d2, "d3": d3}


def save_state(j, *, cash: float, hwm: float, tier: str = "none", day_start: float = START,
               positions: dict | None = None, marks: dict | None = None, resting: list | None = None) -> None:
    j.save_state(NOW - timedelta(seconds=30), {
        "version": 1, "saved_ts": (NOW - timedelta(seconds=30)).isoformat(),
        "exchange": {"cash": cash, "fill_seq": 7, "positions": {}, "resting": resting or []},
        "portfolio": {"cash": cash, "marks": marks or {}, "positions": positions or {}},
        "drawdown": {"hwm": hwm, "tier": tier},
        "daily": {"day": DAY0.isoformat(), "day_start_equity": day_start, "halted_until": None},
        "cooldowns": {"until": {}, "consecutive_losses": 0}, "entries": {}, "open_trades": {},
        "degraded_sticky": [],
    })


def write_recorder_status(root: Path, age_s: float = 10, healthy: bool = True) -> None:
    p = root / "data" / "recorder" / "status.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"ts": (NOW - timedelta(seconds=age_s)).isoformat(), "healthy": healthy,
                             "events_total": 123, "gaps": 0, "reconnects": 1, "disk_free_gb": 50.0}),
                 encoding="utf-8")


@pytest.fixture
def populated(root: Path) -> dict[str, Any]:
    j = open_journal(root)
    ids = write_three_trades(j)
    j.write(ModeTransition(ts=DAY0, from_mode=Mode.PREFLIGHT, to_mode=Mode.PAPER_RUNNING, reason="preflight ok"))
    realized = 19.2 - 108.48 - 85.6
    save_state(j, cash=START + realized, hwm=START + 19.2)
    write_recorder_status(root)
    j.close_sync()
    return {"root": root, "ids": ids, "realized": realized}


def _dir_digest(d: Path) -> dict[str, str]:
    return {p.relative_to(d).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(d.rglob("*")) if p.is_file()}


# ----------------------------------------------------------------------------- empty states
def test_no_data_at_all_returns_a_complete_empty_payload_and_creates_nothing(root: Path) -> None:
    s = make_reader(root).snapshot()
    assert not (root / "data").exists(), "a read must never create the data dir or a journal"
    assert s["execution_mode"] == "PAPER"
    assert s["journal_present"] is False
    assert s["trades"] == [] and s["positions"] == [] and s["escalations"] == []
    assert s["stats"]["trades"] == 0 and s["stats"]["win_rate"] is None and s["stats"]["profit_factor"] is None
    a = s["account"]
    assert a["equity"] == START and a["total_pnl"] == 0 and a["drawdown"] == 0 and a["daily_pnl"] == 0
    assert s["equity_curve"] == [[int(NOW.timestamp()), START]]
    assert s["kill_switch"]["tripped"] is False and s["recorder"] is None
    assert any(w["level"] == "info" for w in s["attention"])
    json.dumps(s)                                                   # fully serialisable


def test_crisis_regime_with_no_trades_is_a_clean_empty_state(root: Path) -> None:
    j = open_journal(root)
    j.write(make_fallback(as_of_ts=NOW - timedelta(minutes=5), decision_ts=NOW - timedelta(minutes=5)))
    j.record_wake("BTC", NOW - timedelta(minutes=5), True, ["heartbeat"])
    j.close_sync()
    s = make_reader(root).snapshot()
    assert s["errors"] == []
    assert s["regime"]["regime"] == "crisis" and s["regime"]["source"] == "fallback"
    assert s["trades"] == [] and s["stats"]["trades"] == 0
    assert s["account"]["equity"] == START                         # no trader_state yet → starting equity
    assert s["brier"] == {"n": 0, "score": None, "last_as_of": None, "window_days": 30}
    assert s["reflex"]["decisions"] == 1 and s["reflex"]["fallbacks"] == 1 and s["reflex"]["fallback_rate"] == 1.0
    assert s["reflex"]["disagreement_rate"] is None                 # no Jev ensembles → undefined, not 0
    assert s["trader_heartbeat"]["age_s"] == 300 and s["trader_heartbeat"]["stale"] is False


def test_corrupt_or_foreign_journal_degrades_per_section(root: Path) -> None:
    (root / "data").mkdir()
    db = sqlite3.connect(root / "data" / "journal.sqlite3")
    db.execute("CREATE TABLE trader_state (id INTEGER PRIMARY KEY, ts TEXT, json TEXT)")
    db.execute("INSERT INTO trader_state VALUES (1, '2026-12-05T11:00:00+00:00', '{not json')")
    db.commit()
    db.close()
    s = make_reader(root).snapshot()                                # missing tables + bad JSON: no exception
    assert any(e.startswith("trader_state") for e in s["errors"])
    assert any(e.startswith("trades") for e in s["errors"])
    assert s["account"]["equity"] == START and s["trades"] == []


def test_unreadable_recorder_status_is_reported_not_raised(root: Path) -> None:
    p = root / "data" / "recorder" / "status.json"
    p.parent.mkdir(parents=True)
    p.write_text("{truncated", encoding="utf-8")
    s = make_reader(root).snapshot()
    assert s["recorder"] is None and any(e.startswith("recorder") for e in s["errors"])


# ----------------------------------------------------------------------------- aggregation
def test_pnl_drawdown_win_rate_and_profit_factor_are_exact(populated: dict[str, Any]) -> None:
    s = make_reader(populated["root"]).snapshot()
    assert s["errors"] == []
    st = s["stats"]
    assert (st["trades"], st["wins"], st["losses"]) == (3, 1, 2)
    assert st["win_rate"] == pytest.approx(1 / 3, abs=1e-4)
    assert st["gross_win"] == pytest.approx(19.2) and st["gross_loss"] == pytest.approx(194.08)
    assert st["profit_factor"] == pytest.approx(19.2 / 194.08, abs=1e-3)
    assert st["realized_pnl"] == pytest.approx(populated["realized"])
    assert st["fees"] == pytest.approx(40 + 40.8 + 24 + 24.48 + 80 + 40.4 + 40.2)

    a = s["account"]
    equity = START + populated["realized"]
    hwm = START + 19.2
    assert a["equity"] == pytest.approx(equity) and a["hwm"] == pytest.approx(hwm)
    assert a["total_pnl"] == pytest.approx(populated["realized"])
    assert a["total_pnl_pct"] == pytest.approx(populated["realized"] / START, abs=1e-5)
    assert a["daily_pnl"] == pytest.approx(populated["realized"])
    assert a["daily_loss_frac"] == pytest.approx(-populated["realized"] / START, abs=1e-5)
    assert a["drawdown"] == pytest.approx((hwm - equity) / hwm, abs=1e-5)
    assert a["drawdown_tier"] == "none" and a["drawdown_tier_computed"] == "none"
    assert s["limits"] == {"daily_loss": 0.03, "caution_daily_loss": 0.02, "dd_step_down": 0.05,
                           "dd_reduce_only": 0.10, "dd_halt": 0.15}


def test_trade_reconstruction_matches_the_portfolio_ledger(populated: dict[str, Any]) -> None:
    """Parity with src/execution/portfolio.py (the trader's own P&L arithmetic) on the same fills."""
    from src.common.journal import Journal
    from src.execution.portfolio import Portfolio

    j = Journal(populated["root"] / "data" / "journal.sqlite3", readonly=True)
    j.start_sync()
    fills = [FillRecord.model_validate_json(r[0]) for r in j.rows("SELECT json FROM fills ORDER BY ts, rowid")]
    j.close_sync()
    pf = Portfolio(START)
    for f in fills:
        pf.apply_fill(f)
    s = make_reader(populated["root"]).snapshot()
    assert s["stats"]["realized_pnl"] == pytest.approx(sum(c.pnl for c in pf.closed), abs=0.01)
    assert s["account"]["equity"] == pytest.approx(pf.view().equity, abs=0.01)


# W8 T2 (specs/12): each round trip names the fill that opened it and the fill that returned it to flat, so the
# trade notifier can match an exit fill to its trade exactly.
def test_rebuild_trades_records_opening_and_flattening_fill_ids() -> None:
    _, reader = _modules()

    def f(fid: str, side: str, qty: float, px: float, leg: str) -> dict[str, Any]:
        return {"fill_id": fid, "symbol": "BTC", "side": side, "qty": qty, "price": px, "fee": 0.0,
                "ts": "2026-12-05T01:00:00+00:00", "leg": leg, "decision_id": None}
    trades = reader.rebuild_trades([
        f("a1", "buy", 0.1, 100.0, "entry"), f("a2", "buy", 0.1, 101.0, "entry"),     # opened in two fills
        f("a3", "sell", 0.1, 102.0, "exit"), f("a4", "sell", 0.1, 103.0, "tp"),        # closed in two fills
        f("b1", "sell", 0.2, 104.0, "entry"), f("b2", "buy", 0.2, 103.0, "stop"),      # a short, one fill each
    ], 0.0)
    assert [(t["entry_fill_id"], t["exit_fill_id"]) for t in trades] == [("a1", "a4"), ("b1", "b2")]


def test_rebuild_trades_without_fill_ids_records_none() -> None:
    _, reader = _modules()
    rows = [{"symbol": "BTC", "side": s, "qty": 1.0, "price": 100.0, "fee": 0.0, "ts": "2026-12-05T01:00:00+00:00"}
            for s in ("buy", "sell")]
    (t,) = reader.rebuild_trades(rows, 0.0)
    assert t["entry_fill_id"] is None and t["exit_fill_id"] is None


def test_closed_trades_carry_fill_ids_and_match_the_page(populated: dict[str, Any]) -> None:
    _, reader = _modules()
    r = make_reader(populated["root"])
    db = reader.connect_ro(r.cfg.journal_path)
    try:
        t1, t2, t3 = r.closed_trades(db)                                             # oldest first
    finally:
        db.close()
    page = r.snapshot()
    assert "entry_fill_id" not in page["trades"][0]                                  # kept out of the 50 KB payload
    assert [round(t["net_pnl"], 4) for t in (t3, t2, t1)] == [row["net_pnl"] for row in page["trades"]]
    assert (t1["entry_fill_id"], t1["exit_fill_id"]) == ("paper-00000001", "paper-00000002")
    assert (t2["entry_fill_id"], t2["exit_fill_id"]) == ("paper-00000003", "paper-00000004")
    assert (t3["entry_fill_id"], t3["exit_fill_id"]) == ("paper-00000005", "paper-00000007")   # two partial exits


def test_trade_rows_carry_sl_tp_fees_slippage_and_judgement(populated: dict[str, Any]) -> None:
    s = make_reader(populated["root"]).snapshot()
    rows = s["trades"]
    assert [r["symbol"] for r in rows] == ["BTC", "ETH", "BTC"]                 # newest first
    t3, t2, t1 = rows
    assert (t1["side"], t1["sl"], t1["tp"], t1["exit_leg"]) == ("long", 49_500.0, 51_000.0, "tp")
    assert t1["net_pnl"] == pytest.approx(19.2) and t1["gross_pnl"] == pytest.approx(100.0)
    assert t1["fees"] == pytest.approx(80.8)
    assert (t1["setup_quality"], t1["confidence"]) == (3, round(make_decision().confidence, 3))
    assert t1["r_multiple"] == pytest.approx(19.2 / (500 * 0.1), abs=1e-3)
    slip = 1e-4 / (1 + 1e-4)                                                     # 1 bp per taker fill; TP limit: 0
    assert t1["slippage_est"] == pytest.approx(0.1 * 50_000 * slip, abs=1e-4)
    assert (t2["side"], t2["sl"], t2["tp"], t2["exit_leg"]) == ("short", 3_060.0, 2_900.0, "stop")
    assert t2["net_pnl"] == pytest.approx(-108.48)
    assert t2["slippage_est"] == pytest.approx((3_000 + 3_060) * slip, abs=1e-4)
    assert t3["exit_px"] == pytest.approx(50_375.0) and t3["qty"] == pytest.approx(0.2)
    assert t3["net_pnl"] == pytest.approx(-85.6) and t3["exit_leg"] == "exit"
    for r in rows:
        assert {"entry_ts", "exit_ts", "entry_px", "exit_px", "sl", "tp", "fees", "slippage_est", "net_pnl"} <= set(r)


def test_equity_curve_is_realized_then_current(populated: dict[str, Any]) -> None:
    s = make_reader(populated["root"]).snapshot()
    curve = s["equity_curve"]
    assert [p[1] for p in curve] == pytest.approx([START, START + 19.2, START + 19.2 - 108.48,
                                                   START + populated["realized"], START + populated["realized"]])
    assert [p[0] for p in curve] == sorted(p[0] for p in curve)
    assert curve[-1] == [int(NOW.timestamp()), s["account"]["equity"]]


def test_reflex_telemetry_brier_and_escalations(populated: dict[str, Any]) -> None:
    j = open_journal(populated["root"])
    t = NOW - timedelta(hours=1)
    j.write(make_decision(decision_id=uuid4(), symbol="ETH", as_of_ts=t, decision_ts=t,
                          raw=make_raw(abstain=AbstainReason.UNSTABLE, disagreement=0.6, consensus=0.6)))
    j.write(make_fallback(decision_id=uuid4(), symbol="BTC", as_of_ts=t, decision_ts=t))
    j.write(make_decision(decision_id=uuid4(), symbol="BTC", as_of_ts=NOW - timedelta(hours=30),
                          decision_ts=NOW - timedelta(hours=30), raw=make_raw(disagreement=1.0)))   # outside 24 h
    for i, w in enumerate((True, False, False, False)):
        j.record_wake("BTC", NOW - timedelta(minutes=5 * (i + 1)), w, ["vol"] if w else [])
    for p, label, origin in ((0.8, 1, "shadow:jev"), (0.6, 0, "shadow:jev"), (0.9, 0, "shadow:rule_baseline")):
        j.record_outcome(decision_id=uuid4(), symbol="BTC", as_of_ts=NOW - timedelta(days=1), side="long", p_dir=p,
                         regime="trending", label=label, r_multiple=0.0, origin=origin)
    j.record_outcome(decision_id=uuid4(), symbol="BTC", as_of_ts=NOW - timedelta(days=45), side="long", p_dir=0.0,
                     regime="trending", label=1, r_multiple=0.0, origin="shadow:jev")             # outside 30 d
    j.write(EscalationEvent(kind="disagreement_high", severity=Severity.WARN, symbol="ETH", decision_id=None,
                            ts=NOW - timedelta(minutes=3), detail="pairwise 0.6", dedupe_key="disagreement_high:ETH"))
    j.close_sync()

    s = make_reader(populated["root"]).snapshot()
    r = s["reflex"]
    assert (r["decisions"], r["jev_decisions"], r["fallbacks"]) == (5, 4, 1)
    assert r["disagreement_mean"] == pytest.approx((0 + 0.4 + 0.2 + 0.6) / 4)
    assert r["disagreement_rate"] == pytest.approx(3 / 4)
    assert r["instability_veto_rate"] == pytest.approx(1 / 4)
    assert r["fallback_rate"] == pytest.approx(1 / 5)
    assert (r["wake_checks"], r["wake_pass_rate"]) == (4, 0.25)
    b = s["brier"]
    assert b["n"] == 2 and b["score"] == pytest.approx((0.2 ** 2 + 0.6 ** 2) / 2)
    assert s["escalations"] == [{"kind": "disagreement_high", "severity": "warn", "count": 1,
                                 "last_ts": (NOW - timedelta(minutes=3)).isoformat(), "detail": "pairwise 0.6"}]


def test_fills_before_an_operator_reset_belong_to_the_previous_account(populated: dict[str, Any]) -> None:
    j = open_journal(populated["root"])
    j.reset_state(DAY0 + timedelta(hours=5))                        # archives state; trades above are older
    j.close_sync()
    s = make_reader(populated["root"]).snapshot()
    assert s["stats"]["trades"] == 0 and s["trades"] == []
    assert s["account"]["equity"] == START


def test_open_position_uses_liquidation_equity_and_flags_a_missing_stop(root: Path) -> None:
    j = open_journal(root)
    cash = START - 0.1 * 50_000 - 40.0
    pos = {"BTC": {"qty": 0.1, "avg_px": 50_000.0, "fees": 40.0, "opened_ts": DAY0.isoformat(),
                   "stop_px": 49_000.0, "tp_px": 52_000.0},
           "ETH": {"qty": -1.0, "avg_px": 3_000.0, "fees": 24.0, "opened_ts": DAY0.isoformat(),
                   "stop_px": None, "tp_px": None}}
    marks = {"BTC": 49_000.0, "ETH": 3_000.0}
    resting = [{"client_order_id": "s", "symbol": "BTC", "leg": "stop", "side": "sell", "qty": 0.1,
                "trigger_px": 49_000.0, "limit_px": None},
               {"client_order_id": "t", "symbol": "BTC", "leg": "tp", "side": "sell", "qty": 0.1,
                "trigger_px": None, "limit_px": 52_000.0}]
    save_state(j, cash=cash + 3_000.0 - 24.0, hwm=START, positions=pos, marks=marks, resting=resting)
    j.close_sync()
    s = make_reader(root).snapshot()
    exit_cost = (80.0 + 1.0) / 1e4                                   # uk_spot_market: taker exit + 1 bp slippage
    expected = (cash + 3_000.0 - 24.0) + 0.1 * 49_000 * (1 - exit_cost) + (-1.0 * 3_000 - 3_000 * exit_cost)
    assert s["account"]["equity"] == pytest.approx(expected, abs=0.01)
    btc, eth = s["positions"]
    assert (btc["side"], btc["sl"], btc["tp"], btc["protected"]) == ("long", 49_000.0, 52_000.0, True)
    assert btc["upnl"] == pytest.approx(-100.0)
    assert (eth["side"], eth["protected"]) == ("short", False)
    assert any(w["level"] == "critical" and "ETH" in w["msg"] for w in s["attention"])


@pytest.mark.parametrize(("hwm_factor", "level", "tier"), [
    (1 / 0.94, "warn", "step_down"), (1 / 0.89, "danger", "reduce_only"), (1 / 0.84, "critical", "halt")])
def test_drawdown_ladder_warnings(root: Path, hwm_factor: float, level: str, tier: str) -> None:
    j = open_journal(root)
    save_state(j, cash=START, hwm=START * hwm_factor, tier=tier, day_start=START)
    j.close_sync()
    s = make_reader(root).snapshot()
    assert s["account"]["drawdown_tier_computed"] == tier
    assert any(w["level"] == level and "Drawdown" in w["msg"] for w in s["attention"])


def test_daily_loss_limit_warning(root: Path) -> None:
    j = open_journal(root)
    save_state(j, cash=START * 0.965, hwm=START, day_start=START)
    j.close_sync()
    s = make_reader(root).snapshot()
    assert s["account"]["daily_loss_frac"] == pytest.approx(0.035)
    assert any(w["level"] == "danger" and "Daily loss" in w["msg"] for w in s["attention"])


def test_kill_switch_armed_is_reported_with_its_reason(root: Path) -> None:
    (root / "KILL_SWITCH").write_text("2026-12-05T11:00:00+00:00 drawdown 15 %\n", encoding="utf-8")
    s = make_reader(root).snapshot()
    assert s["kill_switch"] == {"tripped": True, "reason": "2026-12-05T11:00:00+00:00 drawdown 15 %"}
    assert s["attention"][0]["level"] == "critical" and "Kill switch" in s["attention"][0]["msg"]


def test_heartbeats_and_execution_mode(populated: dict[str, Any]) -> None:
    root = populated["root"]
    write_recorder_status(root, age_s=600, healthy=True)
    s = make_reader(root, {"EXECUTION_MODE": "live"}).snapshot()
    assert s["execution_mode"] == "LIVE"
    assert s["recorder"]["stale"] is True and s["recorder"]["age_s"] == 600
    assert s["trader_heartbeat"]["age_s"] == 30 and s["trader_heartbeat"]["stale"] is False
    assert s["mode"]["mode"] == "PAPER_RUNNING"
    assert make_reader(root, {"EXECUTION_MODE": "LIVE"}).snapshot()["execution_mode"] == "PAPER"   # exact match only


def test_payload_stays_under_50_kb_with_a_long_history(root: Path) -> None:
    j = open_journal(root)
    t = DAY0 - timedelta(days=20)
    for i in range(600):
        did = uuid4()
        order(j, f"e{i}", did, "BTC", "entry", "buy", 0.01)
        order(j, f"s{i}", did, "BTC", "stop", "sell", 0.01, trigger=49_000.0)
        fill(j, 2 * i + 1, f"e{i}", "BTC", "buy", 0.01, 50_000.0, t)
        fill(j, 2 * i + 2, f"s{i}", "BTC", "sell", 0.01, 50_000.0 + (100 if i % 2 else -100), t + timedelta(minutes=1))
        t += timedelta(minutes=30)
    for i in range(288):                                            # a busy last day: every bar woke Jev and failed
        ts = NOW - timedelta(minutes=5 * (i + 1))
        did = uuid4()
        j.record_wake("BTC", ts, True, ["vol", "flow", "breakout"])
        j.write(make_decision(decision_id=did, symbol="BTC", as_of_ts=ts, decision_ts=ts))
        gate(j, did, "G8_RISK_STATE_CODE", "spread 14.2 bp > 10 bp and realised vol in the top decile " * 2)
    j.close_sync()
    s = make_reader(root).snapshot()
    assert len(s["activity"]) == 60 and s["pipeline"]["filtered"] == 288
    assert s["stats"]["trades"] == 600 and len(s["trades"]) == 50
    assert len(s["equity_curve"]) <= 240
    assert len(json.dumps(s, separators=(",", ":")).encode()) < 50_000


# ----------------------------------------------------------------------------- activity feed ("every trade gets a reason")
def gate(j, did, code: str, detail: str = "") -> None:
    from specs.schemas import GateResult, ReasonCode

    rc = ReasonCode(code)
    j.write(GateResult(decision_id=did, passed=rc is ReasonCode.PASSED, reason=rc, detail=detail,
                       escalate=code.startswith("G3_")))


@pytest.fixture
def night(root: Path) -> dict[str, Any]:
    """One hour of trader activity, every kind of event the feed explains (times relative to NOW = 12:00)."""
    j = open_journal(root)
    m = lambda k: NOW - timedelta(minutes=k)                         # noqa: E731
    j.write(ModeTransition(ts=m(70), from_mode=Mode.PREFLIGHT, to_mode=Mode.PAPER_RUNNING, reason="preflight ok"))
    for k in (65, 60, 55):                                          # three stagnant BTC bars → one SKIP ×3 row
        j.record_wake("BTC", m(k), False, [])
    j.record_wake("ETH", m(55), False, [])                          # an ETH skip run of its own
    j.record_wake("BTC", m(50), True, ["vol"])
    d_low = uuid4()
    j.write(make_decision(decision_id=d_low, symbol="BTC", as_of_ts=m(50), decision_ts=m(50)))
    gate(j, d_low, "G5_CONFIDENCE", "0.74 <= 0.80")
    j.record_wake("ETH", m(45), True, ["flow"])
    d_cri = uuid4()
    j.write(make_decision(decision_id=d_cri, symbol="ETH", as_of_ts=m(45), decision_ts=m(45)))
    gate(j, d_cri, "G3_ESCALATE_CRISIS", "regime crisis")
    j.record_wake("BTC", m(30), True, ["vol", "breakout"])
    d_in = uuid4()
    j.write(make_decision(decision_id=d_in, symbol="BTC", as_of_ts=m(30), decision_ts=m(30), setup_quality=3))
    gate(j, d_in, "PASSED")
    order(j, "e1", d_in, "BTC", "entry", "buy", 0.05)
    order(j, "s1", d_in, "BTC", "stop", "sell", 0.05, trigger=49_000.0)
    fill(j, 1, "e1", "BTC", "buy", 0.05, 50_000.0, m(30) + timedelta(seconds=2))
    fill(j, 2, "s1", "BTC", "sell", 0.05, 49_000.0, m(10))
    d_fb = uuid4()                                                  # the trader gates fallbacks too: G2 rejects them
    j.write(make_fallback(decision_id=d_fb, symbol="ETH", as_of_ts=m(20), decision_ts=m(20)))
    gate(j, d_fb, "G2_NON_JEV_SOURCE", "fallback")
    j.record_wake("BTC", NOW - timedelta(hours=30), False, [])     # outside the 24 h window
    j.close_sync()
    return {"root": root, "d_in": d_in}


def test_activity_feed_gives_every_event_a_reason(night: dict[str, Any]) -> None:
    s = make_reader(night["root"]).snapshot()
    assert s["errors"] == []
    ev = s["activity"]
    assert [(e["kind"], e["symbol"]) for e in ev] == [
        ("EXIT", "BTC"), ("HOLD", "ETH"), ("ENTER", "BTC"), ("ESCALATE", "ETH"), ("FILTERED", "BTC"),
        ("SKIP", "BTC"), ("SKIP", "ETH"), ("MODE", None)]                       # newest first
    ex, hold, enter, esc, filt, skip_btc, skip_eth, mode = ev
    assert ex["value"] == pytest.approx(-50.0 - 0.05 * 50_000 * 0.008 - 0.05 * 49_000 * 0.008)
    assert "stop-loss" in ex["reason"]
    assert "fallback" in hold["reason"] and "timeout" in hold["reason"] and hold["outcome"] == "no order"
    assert enter["value"] == pytest.approx(0.25)                    # 0.05 × 50 000 of 10 000 equity
    assert enter["decision_id"] == str(night["d_in"]) and "setup 3" in enter["ctx"]
    assert "crisis" in esc["reason"] and esc["outcome"] == "escalated"
    assert filt["reason"] == "confidence ≤ 0.80 · 0.74 <= 0.80" and filt["outcome"] == "not traded"
    assert "long" in filt["ctx"] and "trending" in filt["ctx"]
    assert (skip_btc["n"], skip_eth["n"]) == (3, 1) and "stagnant" in skip_btc["reason"]
    assert skip_btc["ts"] == (NOW - timedelta(minutes=55)).isoformat()   # a run is stamped at its last bar
    assert skip_btc["since"] == (NOW - timedelta(minutes=65)).isoformat()
    assert "PAPER_RUNNING" in mode["reason"]
    for e in ev:
        assert set(e) >= {"ts", "kind", "symbol", "reason", "outcome"}

    p = s["pipeline"]
    assert (p["wake_checks"], p["wakes"], p["decisions"], p["fallbacks"]) == (7, 3, 4, 1)
    assert (p["passed"], p["filtered"], p["escalated"], p["entries"], p["exits"]) == (1, 1, 1, 1, 1)
    assert p["top_filters"] == [{"code": "G5_CONFIDENCE", "label": "confidence ≤ 0.80", "n": 1}]
    assert p["last_size"] == pytest.approx(0.25)
    btc = next(x for x in p["symbols"] if x["symbol"] == "BTC")
    assert btc["triggers"] == ["vol", "breakout"] and btc["wake"] is True and btc["direction"] == "long"
    eth = next(x for x in p["symbols"] if x["symbol"] == "ETH")
    assert eth["source"] == "fallback" and eth["regime"] == "crisis"
    assert p["logged"] == 7 + 4 + 1 + 1                             # wake checks + decisions + exits + modes


def test_jev_decision_without_a_gate_row_is_pending_then_ungated_not_hold(root: Path) -> None:
    """A risk-engine exception sends the trader to HALTED without a GateResult: never dress that up as a HOLD."""
    j = open_journal(root)
    for k, sym in ((1, "BTC"), (30, "ETH")):
        t = NOW - timedelta(minutes=k)
        j.write(make_decision(decision_id=uuid4(), symbol=sym, as_of_ts=t, decision_ts=t))
    j.close_sync()
    s = make_reader(root).snapshot()
    assert [(e["kind"], e["symbol"]) for e in s["activity"]] == [("PENDING", "BTC"), ("UNGATED", "ETH")]
    assert "no gate result" in s["activity"][1]["reason"]
    p = s["pipeline"]
    assert (p["passed"], p["filtered"], p["escalated"], p["fallbacks"]) == (0, 0, 0, 0)


def test_entry_sizes_ignore_fills_before_an_operator_reset(root: Path) -> None:
    j = open_journal(root)
    t = NOW - timedelta(hours=3)
    did = uuid4()
    j.write(make_decision(decision_id=did, symbol="BTC", as_of_ts=t, decision_ts=t))
    gate(j, did, "PASSED")
    order(j, "e", did, "BTC", "entry", "buy", 0.05)
    fill(j, 1, "e", "BTC", "buy", 0.05, 50_000.0, t)
    save_state(j, cash=START, hwm=START)
    assert j.reset_state(NOW - timedelta(hours=1))                 # the fill belongs to the previous paper account
    j.close_sync()
    s = make_reader(root).snapshot()
    enter = next(e for e in s["activity"] if e["kind"] == "ENTER")
    assert enter["outcome"] == "no fill" and enter["value"] is None
    assert s["pipeline"]["entries"] == 0 and s["pipeline"]["last_size"] is None


def test_activity_feed_is_capped_and_skip_runs_break_on_a_wake(root: Path) -> None:
    j = open_journal(root)
    for i in range(200):                                            # alternate skip / wake: 100 separate runs
        j.record_wake("BTC", NOW - timedelta(minutes=5 * (i + 1)), bool(i % 2), ["vol"] if i % 2 else [])
    j.close_sync()
    s = make_reader(root).snapshot()
    assert len(s["activity"]) == 60 and all(e["kind"] == "SKIP" and e["n"] == 1 for e in s["activity"])
    assert s["pipeline"]["wake_checks"] == 200 and s["pipeline"]["wakes"] == 100


def test_activity_feed_degrades_alone(root: Path) -> None:
    s = make_reader(root).snapshot()
    assert s["activity"] == [] and s["pipeline"] is None
    (root / "data").mkdir()
    db = sqlite3.connect(root / "data" / "journal.sqlite3")
    db.execute("CREATE TABLE fills (fill_id TEXT, client_order_id TEXT, symbol TEXT, ts TEXT, json TEXT)")
    db.execute("CREATE TABLE orders (client_order_id TEXT, decision_id TEXT, leg TEXT, status TEXT, json TEXT)")
    db.commit()
    db.close()
    s = make_reader(root).snapshot()
    assert s["activity"] == [] and s["pipeline"] is None
    assert any(e.startswith("activity") for e in s["errors"])


# ----------------------------------------------------------------------------- read-only guarantees
def test_connection_is_read_only(populated: dict[str, Any]) -> None:
    _, reader = _modules()
    db = reader.connect_ro(populated["root"] / "data" / "journal.sqlite3")
    try:
        with pytest.raises(sqlite3.OperationalError):
            db.execute("DELETE FROM fills")
        with pytest.raises(sqlite3.OperationalError):
            db.execute("CREATE TABLE x (a)")
    finally:
        db.close()
    assert reader.connect_ro(populated["root"] / "data" / "missing.sqlite3") is None
    assert not (populated["root"] / "data" / "missing.sqlite3").exists()


def test_snapshot_leaves_every_data_file_byte_identical(populated: dict[str, Any]) -> None:
    data = populated["root"] / "data"
    before = _dir_digest(data)
    for _ in range(3):
        make_reader(populated["root"]).snapshot()
    assert _dir_digest(data) == before


def test_reads_beside_a_live_writer_without_blocking_it(root: Path) -> None:
    j = open_journal(root)                                          # WAL writer stays open, like the trader
    write_three_trades(j)
    r = make_reader(root)
    assert r.snapshot()["stats"]["trades"] == 3
    j.db.execute("BEGIN IMMEDIATE")                                 # writer holds the write lock mid-transaction
    fill(j, 99, "c1e", "BTC", "buy", 0.1, 50_000.0, NOW)
    s = r.snapshot()                                                # WAL: readers never wait on the writer
    assert s["stats"]["trades"] == 3 and s["errors"] == []
    j.db.execute("COMMIT")                                          # and the reader never blocked the writer
    j.close_sync()


def test_dashboard_never_imports_the_trading_stack() -> None:
    pkg = ROOT / "src" / "dashboard"
    for path in pkg.rglob("*.py"):
        mods: set[str] = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                mods |= {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                mods.add(node.module)
        bad = {m for m in mods for b in FORBIDDEN if m == b or m.startswith(b + ".")}
        assert not bad, f"{path.relative_to(ROOT).as_posix()} imports {bad}"
    code = ("import sys, json; sys.path.insert(0, sys.argv[1]); import src.dashboard.app, src.dashboard.__main__;"
            "print(json.dumps(sorted(sys.modules)))")
    proc = subprocess.run([sys.executable, "-I", "-c", code, str(ROOT)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-2000:]
    loaded = set(json.loads(proc.stdout))
    assert not {m for m in loaded for b in FORBIDDEN if m == b or m.startswith(b + ".")}


# ----------------------------------------------------------------------------- HTTP surface
@pytest.fixture
def client(populated: dict[str, Any]):
    from fastapi.testclient import TestClient

    app, _ = _modules()
    with TestClient(app.create_app(make_reader(populated["root"]), cache_ttl_s=0.0),
                    base_url="http://127.0.0.1:8080") as c:
        yield c


def test_api_dashboard_and_health(client) -> None:
    r = client.get("/api/dashboard")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    assert r.headers["cache-control"] == "no-store" and "default-src 'none'" in r.headers["content-security-policy"]
    body = r.json()
    assert body["stats"]["trades"] == 3 and len(r.content) < 50_000
    h = client.get("/api/health")
    assert h.status_code == 200 and h.json()["ok"] is True and h.json()["journal_present"] is True


def test_index_is_served_and_the_api_is_get_only(client) -> None:
    r = client.get("/")
    assert r.status_code == 200 and "visibilityState" in r.text
    assert client.post("/api/dashboard").status_code == 405
    assert client.get("/favicon.ico").status_code == 204
    assert client.get("/docs").status_code == 404 and client.get("/openapi.json").status_code == 404


def test_foreign_host_header_is_rejected(client) -> None:
    """DNS rebinding: a page on another origin resolving to 127.0.0.1 sends its own Host header."""
    assert client.get("/api/dashboard", headers={"host": "evil.example:8080"}).status_code == 400
    assert client.get("/api/dashboard", headers={"host": "localhost:8080"}).status_code == 200


def test_poll_results_are_coalesced(populated: dict[str, Any]) -> None:
    _, reader = _modules()
    calls = []
    r = make_reader(populated["root"])
    orig = r.snapshot
    r.snapshot = lambda: calls.append(1) or orig()                  # type: ignore[method-assign]
    c = reader.CachedReader(r, ttl_s=60.0)
    for _ in range(5):
        c.snapshot()
    assert len(calls) == 1


def test_server_binds_loopback_only() -> None:
    from src.common.errors import ConfigError

    app, _ = _modules()
    assert app.server_settings({}) == app.ServerSettings("127.0.0.1", 8080)
    assert app.server_settings({"DASHBOARD_HOST": "localhost", "DASHBOARD_PORT": "9090"}).port == 9090
    for bad in ({"DASHBOARD_HOST": "0.0.0.0"}, {"DASHBOARD_HOST": "192.168.1.5"}, {"DASHBOARD_PORT": "80"},
                {"DASHBOARD_PORT": "abc"}):
        with pytest.raises(ConfigError):
            app.server_settings(bad)


# ----------------------------------------------------------------------------- static page & deployment
def test_static_page_is_self_contained_and_polls_only_when_visible() -> None:
    html = (ROOT / "src" / "dashboard" / "static" / "index.html").read_text(encoding="utf-8")
    refs = [u for u in __import__("re").findall(r"https?://[^\s\"')]+", html) if u != "http://www.w3.org/2000/svg"]
    assert refs == [], f"external references: {refs}"
    assert "<script src" not in html and "<link" not in html
    assert 'document.visibilityState === "visible"' in html and "visibilitychange" in html
    assert "POLL_MS = 5000" in html and "/api/dashboard" in html
    assert "innerHTML" not in html                                  # journal strings are rendered as text only
    assert len(html.encode()) < 64_000                              # one unminified file: terminal layout + agent rail
    assert "prefers-reduced-motion" in html                         # motion is optional, never required to read it


def test_systemd_unit_caps_resources_and_stays_read_only() -> None:
    unit = (ROOT / "deploy" / "dashboard.service").read_text(encoding="utf-8")
    lines = {ln.strip() for ln in unit.splitlines()}
    for want in ("MemoryMax=64M", "CPUQuota=10%", "Restart=on-failure", "ProtectSystem=strict",
                 "ReadOnlyPaths=/var/lib/tradingagents", "NoNewPrivileges=true", "IPAddressAllow=localhost",
                 "ExecStart=/opt/tradingagents/.venv/bin/python -m src.dashboard"):
        assert want in lines, want
    assert "0.0.0.0" not in unit and "ReadWritePaths" not in unit
    env_files = [ln for ln in lines if ln.startswith("EnvironmentFile")]
    assert env_files and not any("trader.env" in ln for ln in env_files), "the dashboard must not load the API key"
