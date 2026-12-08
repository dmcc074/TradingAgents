"""P1 tripwire (specs/17 D1): the journal never silently overwrites a fill.

An identical re-write is a no-op. A DIFFERENT fill arriving with an existing fill_id keeps the original row and
journals one CRITICAL `reconciliation` escalation (deduplicated per hour), so a future id-reuse bug is loud.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from specs.schemas import FillRecord
from tests.test_dashboard import DAY0, make_reader, open_journal, root  # noqa: F401  (fixture used by name)


def _fill(price: float = 100.0, ts=DAY0, fid: str = "paper-00000001") -> FillRecord:
    return FillRecord(fill_id=fid, client_order_id="c1", symbol="BTC", side="buy", qty=1.0, price=price,
                      fee=0.1, liquidity="taker", ts=ts)


def _rows(j: Any) -> list[tuple[str, str]]:
    return j.rows("SELECT fill_id, json FROM fills")


def _escalations(j: Any) -> list[tuple[Any, ...]]:
    return j.rows("SELECT kind, severity, count, json FROM escalations")


def test_identical_rewrite_is_a_no_op(root: Path) -> None:
    j = open_journal(root)
    j.write(_fill())
    before = _rows(j)
    j.write(_fill())
    assert _rows(j) == before and _escalations(j) == []
    j.close_sync()


def test_a_different_fill_with_an_existing_id_keeps_the_original_and_escalates(
        root: Path, caplog: pytest.LogCaptureFixture) -> None:
    j = open_journal(root)
    j.write(_fill(price=100.0))
    original = _rows(j)
    with caplog.at_level("CRITICAL"):
        j.write(_fill(price=200.0, ts=DAY0 + timedelta(minutes=5)))
    assert _rows(j) == original                                         # the first fill is never overwritten
    ((kind, severity, count, raw),) = _escalations(j)
    assert (kind, severity, count) == ("reconciliation", "critical", 1)
    assert "paper-00000001" in raw and "original kept" in raw
    assert "paper-00000001" in caplog.text
    j.write(_fill(price=300.0, ts=DAY0 + timedelta(minutes=6)))       # same hour: deduplicated, counted
    assert [r[2] for r in _escalations(j)] == [2]
    assert _rows(j) == original
    j.close_sync()


def test_a_new_fill_id_is_still_written(root: Path) -> None:
    j = open_journal(root)
    j.write(_fill())
    j.write(_fill(fid="paper-00000002", price=101.0))
    assert [r[0] for r in _rows(j)] == ["paper-00000001", "paper-00000002"] and _escalations(j) == []
    j.close_sync()


def test_the_conflict_shows_on_the_dashboard(root: Path) -> None:
    j = open_journal(root)
    now = make_reader(root).clock()
    j.write(_fill(ts=now - timedelta(minutes=10)))
    j.write(_fill(price=200.0, ts=now - timedelta(minutes=5)))
    j.close_sync()
    esc = make_reader(root).snapshot()["escalations"]
    assert [(e["kind"], e["severity"]) for e in esc] == [("reconciliation", "critical")]
    assert "paper-00000001" in esc[0]["detail"]
