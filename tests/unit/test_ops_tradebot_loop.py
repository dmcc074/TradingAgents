"""W8 trade notifier, polling loop and entry point (src/ops/tradebot.py run/main; specs/12 T4).

A fake sender (scripted ok / failed / rejected) and a recording sleep drive the loop against a real journal. Covers:
first start anchors without replaying, the cursor moves only after an accepted send (at-least-once), backoff,
a revoked token stops the unit, opt-in, a missing journal, burst summaries, re-anchoring, and token hygiene.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from specs.schemas import Mode, ModeTransition
from tests.conftest import impl, make_decision
from tests.test_dashboard import (  # noqa: F401  (pytest fixtures are used by name)
    ENV, NOW, fill, open_journal, order, populated, root,
)

TOKEN = "tk_tradebotlooptokenvalue000000"


def tb():
    return impl("src.ops.tradebot")


class Sender:
    def __init__(self, *results: str) -> None:
        self.results = list(results)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, topic_url: str, token: str, title: str, text: str, priority: str, *, tags: str = "",
                 log_prefix: str = "") -> str:
        self.calls.append({"url": topic_url, "token": token, "title": title, "body": text, "priority": priority,
                           "tags": tags})
        return self.results.pop(0) if self.results else "ok"

    @property
    def titles(self) -> list[str]:
        return [c["title"] for c in self.calls]


class Sleep:
    def __init__(self) -> None:
        self.calls: list[float] = []

    def __call__(self, s: float) -> None:
        self.calls.append(s)


def _env(root: Path, **extra: str) -> dict[str, str]:
    return {**ENV, "TA_TRADES_TOKEN": TOKEN, "TA_OPS_STATE_DIR": str(root / "ops"), **extra}


def _run(root: Path, sender: Sender, polls: int, sleep: Sleep | None = None, **extra: str) -> int:
    t = tb()
    return t.run(t.Config.from_env(_env(root, **extra), root), sender=sender, sleep=sleep or Sleep(),
                 max_polls=polls)


def _cursor(root: Path):
    return tb().Cursor.load(root / "ops" / "tradebot.json")


def _anchor(root: Path):
    from src.dashboard.reader import connect_ro

    db = connect_ro(root / "data" / "journal.sqlite3")
    try:
        return tb().anchor(db)
    finally:
        db.close()


def _new_trade_entry(root: Path, fid: int = 20) -> None:
    j = open_journal(root)
    did = uuid4()
    ts = NOW + timedelta(minutes=fid)
    j.write(make_decision(decision_id=did, symbol="ETH", as_of_ts=ts, decision_ts=ts))
    order(j, f"n{fid}", did, "ETH", "entry", "buy", 1.0)
    order(j, f"n{fid}s", did, "ETH", "stop", "sell", 1.0, trigger=2_950.0)
    fill(j, fid, f"n{fid}", "ETH", "buy", 1.0, 3_000.0, ts)
    j.close_sync()


# ---------------------------------------------------------------- start-up
def test_first_start_anchors_and_does_not_replay(populated: dict[str, Any]) -> None:
    root = populated["root"]
    s = Sender()
    assert _run(root, s, polls=3) == 0
    assert s.titles == ["PAPER - trade alerts on"]                    # 7 old fills, 1 old mode: none replayed
    assert "paper-00000007" in s.calls[0]["body"]
    assert _cursor(root) == _anchor(root)


def test_a_new_fill_after_start_is_sent_once(populated: dict[str, Any]) -> None:
    root = populated["root"]
    _run(root, Sender(), polls=1)
    _new_trade_entry(root)
    s = Sender()
    _run(root, s, polls=3)
    assert s.titles == ["PAPER - ETH LONG opened"]
    assert "stop 2,950.00" in s.calls[0]["body"]
    assert s.calls[0]["url"] == "http://127.0.0.1:8090/ta-trades" and s.calls[0]["token"] == TOKEN
    assert _cursor(root) == _anchor(root)


def test_a_restart_does_not_replay(populated: dict[str, Any]) -> None:
    root = populated["root"]
    _run(root, Sender(), polls=1)
    _new_trade_entry(root)
    _run(root, Sender(), polls=1)
    s = Sender()
    _run(root, s, polls=2)                                          # a fresh process, same cursor file
    assert s.calls == []


def test_mode_changes_are_sent(populated: dict[str, Any]) -> None:
    root = populated["root"]
    _run(root, Sender(), polls=1)
    j = open_journal(root)
    j.write(ModeTransition(ts=NOW, from_mode=Mode.BOOT, to_mode=Mode.PREFLIGHT, reason="boot"))
    j.write(ModeTransition(ts=NOW, from_mode=Mode.PAPER_RUNNING, to_mode=Mode.HALTED, reason="G0_KILL_SWITCH"))
    j.close_sync()
    s = Sender()
    _run(root, s, polls=1)
    assert [(c["title"], c["priority"]) for c in s.calls] == [("PAPER - trader HALTED", "5")]   # BOOT→PREFLIGHT not sent
    assert _cursor(root).mode_id == 3


# ---------------------------------------------------------------- delivery (T4)
def test_failed_send_keeps_the_cursor_and_retries(populated: dict[str, Any]) -> None:
    root = populated["root"]
    _run(root, Sender(), polls=1)
    before = _cursor(root)
    _new_trade_entry(root)
    s, z = Sender("failed"), Sleep()
    _run(root, s, polls=1, sleep=z)
    assert _cursor(root) == before                                  # not delivered → not advanced
    _run(root, s, polls=1, sleep=z)
    assert s.titles == ["PAPER - ETH LONG opened"] * 2
    assert _cursor(root) == _anchor(root)


def test_backoff_sequence_then_reset(populated: dict[str, Any]) -> None:
    root = populated["root"]
    _run(root, Sender(), polls=1)
    _new_trade_entry(root)
    s, z = Sender("failed", "failed", "failed", "failed", "failed"), Sleep()
    _run(root, s, polls=7, sleep=z)
    assert z.calls == [5, 10, 20, 60, 60, 5.0, 5.0]                # 5 failures, then delivered, then normal polls
    assert len(s.calls) == 6


def test_a_partial_batch_resumes_where_it_stopped(populated: dict[str, Any]) -> None:
    root = populated["root"]
    _run(root, Sender(), polls=1)
    _new_trade_entry(root, 20)
    _new_trade_entry(root, 21)
    s = Sender("ok", "failed")
    _run(root, s, polls=2)
    assert s.titles == ["PAPER - ETH LONG opened"] * 3               # 20 ok, 21 failed, 21 again ok
    assert [c["body"].splitlines()[-1] for c in s.calls] == ["fill paper-00000020", "fill paper-00000021",
                                                             "fill paper-00000021"]


def test_rejected_token_exits_2_without_moving(populated: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    root = populated["root"]
    _run(root, Sender(), polls=1)
    before = _cursor(root)
    _new_trade_entry(root)
    assert _run(root, Sender("rejected"), polls=5) == 2
    assert _cursor(root) == before
    assert "token rejected" in capsys.readouterr().out


def test_burst_becomes_one_summary(populated: dict[str, Any]) -> None:
    root = populated["root"]
    t = tb()
    t.START.save(root / "ops" / "tradebot.json")                    # e.g. a long outage since before any trade
    s = Sender()
    _run(root, s, polls=2, TA_TRADES_BURST_MAX="3")
    assert s.titles == ["PAPER - 8 events while alerts were behind"]
    assert _cursor(root) == _anchor(root)


def test_cursor_ahead_of_the_journal_re_anchors(populated: dict[str, Any]) -> None:
    root = populated["root"]
    t = tb()
    t.Cursor(fill_seq=99, mode_id=9).save(root / "ops" / "tradebot.json")
    s = Sender()
    _run(root, s, polls=2)
    assert s.titles == ["PAPER - journal changed, alerts re-anchored"] and s.calls[0]["priority"] == "4"
    assert _cursor(root) == _anchor(root)


# ---------------------------------------------------------------- environment
def test_missing_journal_keeps_polling_and_logs_once(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    s, z = Sender(), Sleep()
    assert _run(root, s, polls=3, sleep=z) == 0
    assert s.calls == [] and z.calls == [5.0, 5.0, 5.0]
    assert capsys.readouterr().out.count("journal not available") == 1


def test_journal_appearing_later_starts_alerts(root: Path) -> None:
    s = Sender()
    _run(root, s, polls=1)
    j = open_journal(root)
    j.write(ModeTransition(ts=NOW, from_mode=Mode.PREFLIGHT, to_mode=Mode.PAPER_RUNNING, reason="ok"))
    j.close_sync()
    _run(root, s, polls=1)
    assert s.titles == ["PAPER - trade alerts on"]


def test_unwritable_state_dir_exits_2(populated: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    root = populated["root"]
    blocker = root / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    assert _run(root, Sender(), polls=2, TA_OPS_STATE_DIR=str(blocker)) == 2
    assert "cannot save the cursor" in capsys.readouterr().out


# ---------------------------------------------------------------- entry point
def test_main_without_token_is_a_no_op(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    s = Sender()
    assert tb().main([], env={**ENV}, root=root, sender=s, sleep=Sleep(), max_polls=2) == 0
    assert s.calls == [] and "not configured" in capsys.readouterr().out


def test_main_bad_config_exits_2(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert tb().main([], env=_env(root, TA_NTFY_URL="http://example.com"), root=root, sender=Sender(),
                     sleep=Sleep(), max_polls=1) == 2
    assert "configuration error" in capsys.readouterr().out


def test_main_runs_and_never_prints_the_token(populated: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    root = populated["root"]
    s = Sender("ok", "failed", "ok")
    _new_trade_entry(root)                                          # before start: anchored past, not sent
    assert tb().main([], env=_env(root), root=root, sender=s, sleep=Sleep(), max_polls=2) == 0
    _new_trade_entry(root, 30)
    tb().main([], env=_env(root), root=root, sender=s, sleep=Sleep(), max_polls=3)
    out = capsys.readouterr()
    text = out.out + out.err
    assert TOKEN not in text and "tk_" not in text
    assert "ta-tradebot: watching http://127.0.0.1:8090/ta-trades" in text
    assert "ta-tradebot: sent: PAPER - ETH LONG opened" in text


# ---------------------------------------------------------------- Phase-5 review fixes
def test_a_message_ntfy_refuses_for_good_is_skipped_and_noted(populated: dict[str, Any]) -> None:
    """Review M3: a permanent 4xx must not stall every later alert (a HALT included)."""
    root = populated["root"]
    _run(root, Sender(), polls=1)
    _new_trade_entry(root, 20)
    _new_trade_entry(root, 21)
    s = Sender("invalid", "ok")
    _run(root, s, polls=1)
    assert [c["body"].splitlines()[-1] for c in s.calls] == [
        "fill paper-00000020", "(1 earlier alert(s) refused by ntfy; journalctl -u ta-tradebot)"]
    assert "fill paper-00000021" in s.calls[1]["body"]
    assert _cursor(root) == _anchor(root)


def test_a_bad_row_does_not_crash_the_loop(populated: dict[str, Any]) -> None:
    import sqlite3

    root = populated["root"]
    _run(root, Sender(), polls=1)
    raw = sqlite3.connect(root / "data" / "journal.sqlite3")
    raw.execute("INSERT INTO fills VALUES ('paper-00000008', 'zz', 'BTC', '2026-12-05T05:00:00+00:00', 'not json')")
    raw.commit()
    raw.close()
    _new_trade_entry(root)
    s = Sender()
    assert _run(root, s, polls=2) == 0
    assert s.titles == ["PAPER - fill paper-00000008 unreadable", "PAPER - ETH LONG opened"]
