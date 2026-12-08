"""specs/18 B (T2): an unwritable data dir stops the trader with exit 2 and one actionable line, not a traceback.

On 2026-12-06..08 a relative TA_DATA_DIR resolved under /opt/tradingagents (read-only under ProtectSystem=strict)
and the trader died with an OSError traceback on every start. Windows ignores read-only directories in os.access,
so EROFS is simulated by monkeypatching.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import os
from pathlib import Path

import pytest

from tests.conftest import impl


def _erofs(*a, **k):
    raise OSError(errno.EROFS, "Read-only file system")


def test_writable_dir_has_no_problem(tmp_path: Path) -> None:
    pf = impl("src.trader.preflight")
    target = tmp_path / "data"
    assert pf.data_dir_problem(target) is None
    assert target.is_dir()


def test_mkdir_failure_is_one_actionable_sentence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pf = impl("src.trader.preflight")
    target = tmp_path / "data"
    monkeypatch.setattr(Path, "mkdir", _erofs)
    msg = pf.data_dir_problem(target)
    assert msg is not None and str(target) in msg
    assert "Read-only file system" in msg and "TA_DATA_DIR=/var/lib/tradingagents/data" in msg
    assert "\n" not in msg


def test_existing_but_unwritable_dir_is_a_problem(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pf = impl("src.trader.preflight")
    real_access = os.access
    monkeypatch.setattr(pf.os, "access", lambda p, mode: False if Path(p) == tmp_path else real_access(p, mode))
    msg = pf.data_dir_problem(tmp_path)
    assert msg is not None and "not writable" in msg and str(tmp_path) in msg


def test_preflight_data_dir_check_uses_the_helper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pf = impl("src.trader.preflight")
    from src.common.config import load_settings

    root = Path(__file__).resolve().parents[2]
    settings = load_settings({"TA_DATA_DIR": str(tmp_path / "data"),
                              "KILL_SWITCH_PATH": str(tmp_path / "KILL_SWITCH")}, root)
    monkeypatch.setattr(pf, "data_dir_problem", lambda p: f"data dir {p} is not writable (test)")
    report = asyncio.run(pf.run_preflight(settings, network=False))
    check = next(c for c in report.checks if c.name == "data_dir")
    assert not check.ok and check.critical and "not writable (test)" in check.detail
    assert not report.ok


def test_run_trader_refuses_with_exit_2_before_opening_the_journal(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    tm = impl("src.trader.main")
    from src.common.config import load_settings

    root = Path(__file__).resolve().parents[2]
    settings = load_settings({"TA_DATA_DIR": str(tmp_path / "data"),
                              "KILL_SWITCH_PATH": str(tmp_path / "KILL_SWITCH")}, root)
    monkeypatch.setattr(Path, "mkdir", _erofs)
    monkeypatch.setattr(tm, "install_system_trust", lambda: None)

    class NoJournal:
        def __init__(self, *a, **k):
            raise AssertionError("journal must not be opened when the data dir is unusable")

    monkeypatch.setattr(tm, "Journal", NoJournal)
    with caplog.at_level(logging.CRITICAL):
        code = asyncio.run(tm.run_trader(settings, asyncio.Event(), env={}))
    assert code == 2
    crit = [r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL]
    assert len(crit) == 1 and "refusing to start" in crit[0] and "TA_DATA_DIR" in crit[0]
    assert str(tmp_path / "data") in crit[0]                  # M3: the line names the path
