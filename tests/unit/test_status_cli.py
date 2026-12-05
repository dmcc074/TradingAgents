"""Runbook monitoring: `python -m src.main --status` is read-only and flags what needs the operator."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from specs.schemas import Mode
from tests.conftest import T0, impl
from tests.unit.test_restart_persistence import NOW, _enter_long, _world


async def _trading_world(tmp_path: Path):
    w = await _world(tmp_path)
    w.mode.transition(Mode.PAPER_RUNNING, "preflight ok")
    await _enter_long(w)
    return w


def _recorder(tmp_path: Path, *, healthy: bool = True, ts=NOW) -> Path:
    p = tmp_path / "recorder" / "status.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"ts": ts.isoformat(), "healthy": healthy, "events_total": 10, "gaps": 0,
                             "reconnects": 0, "disk_free_gb": 50.0}), encoding="utf-8")
    return p


async def test_healthy_trader_reports_ok_with_account_and_positions(tmp_path: Path) -> None:
    w = await _trading_world(tmp_path)
    await w.journal.close()
    st = impl("src.trader.status").collect_status(tmp_path / "journal.sqlite3", _recorder(tmp_path),
                                                  tmp_path / "KILL_SWITCH", NOW + timedelta(seconds=30))
    assert st["healthy"], st["attention"]
    assert st["mode"]["mode"] == "PAPER_RUNNING" and "BTC" in st["account"]["positions"]
    assert st["account"]["positions"]["BTC"]["stop_px"] is not None and st["fills_24h"] >= 1
    text = impl("src.trader.status").format_status(st)
    assert "overall: OK" in text and "BTC" in text


async def test_attention_on_degraded_critical_escalation_kill_switch_and_stale_recorder(tmp_path: Path) -> None:
    w = await _trading_world(tmp_path)
    w.pipeline.degrade("unprotected", "test")
    w.pipeline._escalate("risk_danger", impl("specs.schemas").Severity.CRITICAL, "BTC", None, "test")
    await w.journal.close()
    (tmp_path / "KILL_SWITCH").write_text("x", encoding="utf-8")
    st = impl("src.trader.status").collect_status(tmp_path / "journal.sqlite3",
                                                  _recorder(tmp_path, ts=NOW - timedelta(minutes=10)),
                                                  tmp_path / "KILL_SWITCH", NOW)
    text = " | ".join(st["attention"])
    assert not st["healthy"]
    for needle in ("DEGRADED", "CRITICAL", "kill switch", "recorder"):
        assert needle in text, text


def test_status_without_a_journal_needs_attention_and_creates_nothing(tmp_path: Path) -> None:
    st = impl("src.trader.status").collect_status(tmp_path / "journal.sqlite3", tmp_path / "none.json",
                                                  tmp_path / "KS", T0)
    assert not st["healthy"] and not (tmp_path / "journal.sqlite3").exists()


def test_status_cli_exit_code(tmp_path: Path, capsys) -> None:
    from src.main import main

    rc = main(["--status"], env={"TA_DATA_DIR": str(tmp_path), "KILL_SWITCH_PATH": str(tmp_path / "KS")})
    assert rc == 1 and "ATTENTION" in capsys.readouterr().out
