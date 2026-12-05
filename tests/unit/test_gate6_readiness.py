"""Gate 6 ship-readiness regressions.

1. The review loop "never writes the journal" only by convention: it opened it with the writer's start-up
   (PRAGMA journal_mode=WAL + DDL). Readers now open mode=ro, so a write is impossible, not just absent.
   (SQLite falls back to a read-only open on a read-only file, so the old path also worked there; the
   read-only-file test documents that the reader keeps working under ta-nightly.service's ReadOnlyPaths.)
2. The kill switch was only noticed on a bar close (≤ 5 min) when flat; the deploy README promises ≈ 1 s.
"""

from __future__ import annotations

import os
import sqlite3
import stat
from datetime import datetime, timezone
from pathlib import Path

import pytest

from specs.schemas import Mode
from tests.conftest import T0, impl
from tests.unit.test_restart_persistence import _world


async def test_readonly_journal_reads_but_refuses_writes(tmp_path: Path) -> None:
    jm = impl("src.common.journal")
    j = jm.Journal(tmp_path / "j.sqlite3")
    await j.start()
    j.save_state(datetime(2026, 12, 5, tzinfo=timezone.utc), {"version": 1})
    j.close_sync()
    ro = jm.Journal(tmp_path / "j.sqlite3", readonly=True)
    ro.start_sync()
    try:
        assert ro.load_state() == {"version": 1}
        with pytest.raises(sqlite3.OperationalError):
            ro.save_state(datetime(2026, 12, 6, tzinfo=timezone.utc), {"version": 2})
    finally:
        ro.close_sync()


def test_readonly_journal_never_creates_a_missing_file(tmp_path: Path) -> None:
    jm = impl("src.common.journal")
    with pytest.raises(FileNotFoundError):
        jm.Journal(tmp_path / "missing.sqlite3", readonly=True).start_sync()
    assert not (tmp_path / "missing.sqlite3").exists()


def test_nightly_runs_against_a_read_only_journal_file(tmp_path: Path) -> None:
    from tests.unit.review.test_nightly_postmortem import _seed_journal

    journal = tmp_path / "journal.sqlite3"
    _seed_journal(journal, 60)
    os.chmod(journal, stat.S_IREAD)
    try:
        if os.access(journal, os.W_OK):
            pytest.skip("running with privileges that ignore file permissions")
        nightly = impl("src.review.nightly_postmortem")
        (tmp_path / "c").mkdir()
        (tmp_path / "r").mkdir()
        res = nightly.run_nightly(journal, day=T0.date(), candidates_dir=tmp_path / "c", reports_dir=tmp_path / "r",
                                  model_id="jev-1.14.0", now=T0)
        assert res.n_outcomes == 60
    finally:
        os.chmod(journal, stat.S_IREAD | stat.S_IWRITE)


async def test_heartbeat_kill_switch_check_halts_a_flat_trader(tmp_path: Path) -> None:
    w = await _world(tmp_path)
    w.mode.transition(Mode.PAPER_RUNNING, "test")
    w.pipeline.kill_switch.trip("operator")
    await w.pipeline.check_kill_switch()
    assert w.mode.mode is Mode.HALTED
