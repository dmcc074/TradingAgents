"""W8 trade notifier, pure core (src/ops/tradebot.py; specs/11, specs/12 T3).

The journal is written with the trader's own writer (the dashboard fixtures) and read back read-only. Covers the
configuration, the (ts, fill_id) cursor, batching and burst detection, the PAPER/LIVE label, message rendering for
every fill kind and mode change, and P&L parity with the dashboard.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

import pytest

from specs.schemas import Mode, ModeTransition
from tests.conftest import impl, make_decision
from tests.test_dashboard import (  # noqa: F401  (pytest fixtures are used by name)
    DAY0, ENV, NOW, fill, make_reader, open_journal, order, populated, root, write_three_trades,
)

TOKEN = "tk_tradebottokenvalue000000000"


def tb():
    return impl("src.ops.tradebot")


def _env(root: Path, **extra: str) -> dict[str, str]:
    return {**ENV, "TA_TRADES_TOKEN": TOKEN, "TA_OPS_STATE_DIR": str(root / "ops"), **extra}


def _cfg(root: Path, **extra: str):
    return tb().Config.from_env(_env(root, **extra), root)


@pytest.fixture
def db(populated: dict[str, Any]) -> Iterator[sqlite3.Connection]:
    from src.dashboard.reader import connect_ro

    conn = connect_ro(populated["root"] / "data" / "journal.sqlite3")
    yield conn
    conn.close()


def _start(t) -> Any:
    return t.START


def _messages(root: Path, db: sqlite3.Connection) -> dict[str, Any]:
    """Every fill of the populated journal rendered, keyed by fill id."""
    t = tb()
    batch = t.pending(db, _start(t), limit=50)
    ctx = t.build_context(db, make_reader(root), batch.fills, t.label(db))
    return {f.fill_id: t.render_fill(f, ctx) for f in batch.fills}


# ---------------------------------------------------------------- configuration
def test_no_token_means_not_configured(root: Path) -> None:
    assert tb().Config.from_env({**ENV}, root) is None
    assert tb().Config.from_env({**ENV, "TA_TRADES_TOKEN": "   "}, root) is None


def test_config_defaults(root: Path) -> None:
    c = _cfg(root)
    assert (c.topic, c.poll_s, c.burst_max) == ("ta-trades", 5.0, 10)
    assert c.url == "http://127.0.0.1:8090" and c.topic_url == "http://127.0.0.1:8090/ta-trades"
    assert c.state_path == root / "ops" / "tradebot.json"
    assert c.dash.journal_path == (root / "data" / "journal.sqlite3").resolve()


@pytest.mark.parametrize("key,value", [
    ("TA_NTFY_URL", "http://example.com"), ("TA_TRADES_POLL_S", "1"), ("TA_TRADES_POLL_S", "61"),
    ("TA_TRADES_POLL_S", "abc"), ("TA_TRADES_BURST_MAX", "0"), ("TA_TRADES_BURST_MAX", "51"),
    ("TA_TRADES_BURST_MAX", "2.5"), ("TA_TRADES_TOPIC", "a/b"), ("TA_TRADES_TOPIC", "x" * 65),
])
def test_bad_config_is_an_error(root: Path, key: str, value: str) -> None:
    with pytest.raises(ValueError):
        _cfg(root, **{key: value})


def test_config_never_shows_the_token(root: Path) -> None:
    assert TOKEN not in repr(_cfg(root))


# ---------------------------------------------------------------- cursor
def test_cursor_round_trip_is_atomic(tmp_path: Path) -> None:
    t = tb()
    path = tmp_path / "ops" / "tradebot.json"
    c = t.Cursor(fill_seq=2, mode_id=3, fill_id="paper-00000002", fill_ts="2026-12-05T01:00:00+00:00")
    c.save(path)
    assert t.Cursor.load(path) == c
    assert [p.name for p in path.parent.iterdir()] == ["tradebot.json"]          # no .tmp left behind


@pytest.mark.parametrize("content", [None, "{not json", "[]", '{"fill_seq": "1", "mode_id": 0}',
                                     '{"fill_seq": 1, "mode_id": -1}', '{"fill_seq": true, "mode_id": 0}',
                                     '{"fill_seq": 1, "mode_id": 0, "fill_id": 7}', '{"mode_id": 0}',
                                     '{"fill_ts": "", "fill_id": "", "mode_id": 0}'])
def test_missing_or_corrupt_cursor_loads_as_none(tmp_path: Path, content: str | None) -> None:
    path = tmp_path / "tradebot.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    assert tb().Cursor.load(path) is None


# ---------------------------------------------------------------- reading the journal
def test_pending_returns_everything_after_the_start_in_order(db: sqlite3.Connection) -> None:
    t = tb()
    b = t.pending(db, _start(t), limit=20)
    assert [f.fill_id for f in b.fills] == [f"paper-{i:08d}" for i in range(1, 8)]
    assert [(m.from_mode, m.to_mode) for m in b.modes] == [("PREFLIGHT", "PAPER_RUNNING")]
    assert not b.truncated
    f1 = b.fills[0]
    assert (f1.symbol, f1.side, f1.leg, f1.qty, f1.price, f1.liquidity) == ("BTC", "buy", "entry", 0.1, 50_000.0,
                                                                            "taker")
    assert f1.decision_id is not None and b.fills[5].decision_id is None        # exit orders carry no decision


def test_pending_skips_everything_at_or_before_the_cursor(db: sqlite3.Connection) -> None:
    t = tb()
    f4 = t.pending(db, _start(t), limit=20).fills[3]
    b = t.pending(db, t.Cursor(fill_seq=f4.seq, mode_id=1), limit=20)
    assert [f.fill_id for f in b.fills] == ["paper-00000005", "paper-00000006", "paper-00000007"]
    assert b.modes == []


def test_pending_flags_a_burst(db: sqlite3.Connection) -> None:
    t = tb()
    assert t.pending(db, _start(t), limit=8).truncated is False                 # 7 fills + 1 mode = 8 events
    assert t.pending(db, _start(t), limit=7).truncated is True


def test_a_clock_stepped_backwards_cannot_hide_a_fill(root: Path) -> None:
    """Review M1: fills are keyed by journal insertion order, never by the trader's wall clock."""
    from src.dashboard.reader import connect_ro

    t = tb()
    j = open_journal(root)
    fill(j, 1, "a", "BTC", "buy", 0.1, 50_000.0, DAY0 + timedelta(hours=2))
    j.close_sync()
    conn = connect_ro(root / "data" / "journal.sqlite3")
    try:
        (first,) = t.pending(conn, _start(t), limit=10).fills
        cur = _start(t).advance(first)                                   # sent; the cursor moves past it
    finally:
        conn.close()
    j = open_journal(root)
    fill(j, 2, "b", "BTC", "sell", 0.1, 50_000.0, DAY0 + timedelta(hours=1))   # the clock stepped back an hour
    j.close_sync()
    conn = connect_ro(root / "data" / "journal.sqlite3")
    try:
        assert [f.fill_id for f in t.pending(conn, cur, limit=10).fills] == ["paper-00000002"]
        assert t.moved_backwards(conn, cur) is False
    finally:
        conn.close()


def test_events_keep_each_tables_commit_order(root: Path) -> None:
    """Interleaving by time must never put a later-numbered fill before an earlier one (a merge, not a sort), or a
    failed send part-way through a batch could leave a lower-numbered event behind the cursor."""
    from src.dashboard.reader import connect_ro

    t = tb()
    j = open_journal(root)
    fill(j, 1, "a", "BTC", "buy", 0.1, 50_000.0, DAY0 + timedelta(minutes=5))
    fill(j, 2, "b", "BTC", "buy", 0.1, 50_000.0, DAY0 + timedelta(minutes=1))   # out of time order
    j.write(ModeTransition(ts=DAY0 + timedelta(minutes=9), from_mode=Mode.PAPER_RUNNING, to_mode=Mode.HALTED,
                           reason="x"))
    j.write(ModeTransition(ts=DAY0 + timedelta(minutes=2), from_mode=Mode.HALTED, to_mode=Mode.HALTED, reason="y"))
    j.close_sync()
    conn = connect_ro(root / "data" / "journal.sqlite3")
    try:
        evs = t.pending(conn, _start(t), limit=10).events()
    finally:
        conn.close()
    fills = [e.fill_id for e in evs if isinstance(e, t.FillEvent)]
    modes = [e.id for e in evs if isinstance(e, t.ModeEvent)]
    assert fills == ["paper-00000001", "paper-00000002"] and modes == [1, 2]


def test_events_interleave_fills_and_modes_by_time(root: Path) -> None:
    from src.dashboard.reader import connect_ro

    t = tb()
    j = open_journal(root)
    fill(j, 1, "a", "BTC", "buy", 0.1, 50_000.0, DAY0 + timedelta(minutes=1))
    j.write(ModeTransition(ts=DAY0 + timedelta(minutes=2), from_mode=Mode.PAPER_RUNNING, to_mode=Mode.HALTED,
                           reason="G0_KILL_SWITCH"))
    fill(j, 2, "b", "BTC", "sell", 0.1, 50_000.0, DAY0 + timedelta(minutes=3))
    j.close_sync()
    conn = connect_ro(root / "data" / "journal.sqlite3")
    try:
        evs = t.pending(conn, _start(t), limit=10).events()
    finally:
        conn.close()
    assert [getattr(e, "fill_id", None) or e.to_mode for e in evs] == ["paper-00000001", "HALTED", "paper-00000002"]


def test_cursor_advances_past_each_kind_of_event(db: sqlite3.Connection) -> None:
    t = tb()
    b = t.pending(db, _start(t), limit=20)
    c = _start(t)
    for ev in b.events():
        c = c.advance(ev)
    assert c == t.anchor(db)
    assert t.pending(db, c, limit=20).events() == []


def test_anchor_is_the_newest_event(db: sqlite3.Connection, root: Path) -> None:
    t = tb()
    a = t.anchor(db)
    assert (a.fill_seq, a.fill_id, a.mode_id) == (7, "paper-00000007", 1)
    assert a.fill_ts == (DAY0 + timedelta(hours=3, minutes=40)).isoformat()


def test_anchor_of_an_empty_journal(root: Path) -> None:
    from src.dashboard.reader import connect_ro

    open_journal(root).close_sync()
    conn = connect_ro(root / "data" / "journal.sqlite3")
    try:
        assert tb().anchor(conn) == _start(tb())
        assert tb().label(conn) == "MODE?"
    finally:
        conn.close()


def test_moved_backwards_detects_a_restored_journal(db: sqlite3.Connection) -> None:
    t = tb()
    a = t.anchor(db)
    assert t.moved_backwards(db, a) is False and t.moved_backwards(db, _start(t)) is False
    assert t.moved_backwards(db, t.Cursor(fill_seq=99, mode_id=1)) is True
    assert t.moved_backwards(db, t.Cursor(fill_seq=a.fill_seq, mode_id=5)) is True


# ---------------------------------------------------------------- PAPER / LIVE label (T6)
def _label_after(root: Path, *modes: tuple[Mode, Mode]) -> str:
    from src.dashboard.reader import connect_ro

    j = open_journal(root)
    for i, (a, b) in enumerate(modes):
        j.write(ModeTransition(ts=DAY0 + timedelta(minutes=i), from_mode=a, to_mode=b, reason="r"))
    j.close_sync()
    conn = connect_ro(root / "data" / "journal.sqlite3")
    try:
        return tb().label(conn)
    finally:
        conn.close()


def test_label_comes_from_the_trader_record_not_the_config(root: Path) -> None:
    # EXECUTION_MODE in the notifier's environment must not matter: only the trader's own transitions count
    assert _label_after(root, (Mode.PREFLIGHT, Mode.PAPER_RUNNING), (Mode.PAPER_RUNNING, Mode.HALTED)) == "PAPER"


def test_label_live_only_from_a_live_transition(root: Path) -> None:
    assert _label_after(root, (Mode.PREFLIGHT, Mode.LIVE_RUNNING)) == "LIVE"


def test_a_paper_journal_is_never_labelled_live(db: sqlite3.Connection, populated: dict[str, Any]) -> None:
    assert tb().label(db) == "PAPER"
    for m in _messages(populated["root"], db).values():
        assert m.title.startswith("PAPER - ") and "LIVE" not in m.title + m.body


# ---------------------------------------------------------------- fill messages
def test_opened_message(db: sqlite3.Connection, populated: dict[str, Any]) -> None:
    m = _messages(populated["root"], db)["paper-00000001"]
    assert m.title == "PAPER - BTC LONG opened" and m.priority == "3"
    assert "0.1 @ 50,000.00 (taker)" in m.body and "fee $40.00" in m.body
    assert "stop 49,500.00" in m.body and "TP 51,000.00" in m.body
    assert "signal jev, conf 0." in m.body and "fill paper-00000001" in m.body


def test_closed_at_tp_message(db: sqlite3.Connection, populated: dict[str, Any]) -> None:
    m = _messages(populated["root"], db)["paper-00000002"]
    assert m.title == "PAPER - BTC LONG closed (tp) - +$19.20" and m.priority == "3"
    assert "exit 51,000.00" in m.body and "entry 50,000.00" in m.body and "held 29m" in m.body
    assert "net +$19.20 after $80.80 fees" in m.body
    assert "now: equity $" in m.body and "day " in m.body and "fill paper-00000002" in m.body


def test_closed_at_stop_is_high_priority(db: sqlite3.Connection, populated: dict[str, Any]) -> None:
    m = _messages(populated["root"], db)["paper-00000004"]
    assert m.title == "PAPER - ETH SHORT closed (stop) - -$108.48" and m.priority == "4"
    assert "held 19m" in m.body


def test_partial_exit_then_close(db: sqlite3.Connection, populated: dict[str, Any]) -> None:
    ms = _messages(populated["root"], db)
    assert ms["paper-00000005"].title == "PAPER - BTC LONG opened"
    assert ms["paper-00000006"].title == "PAPER - BTC LONG reduced (exit)"
    assert "0.1 @ 50,500.00" in ms["paper-00000006"].body
    assert ms["paper-00000007"].title == "PAPER - BTC LONG closed (exit) - -$85.60"
    assert "held 39m" in ms["paper-00000007"].body


def test_closed_pnl_matches_the_dashboard(db: sqlite3.Connection, populated: dict[str, Any]) -> None:
    """T5: the phone and the dashboard never disagree."""
    t = tb()
    ms = _messages(populated["root"], db)
    snap = make_reader(populated["root"]).snapshot()
    closing = ["paper-00000007", "paper-00000004", "paper-00000002"]                # snapshot rows: newest first
    for fid, row in zip(closing, snap["trades"]):
        assert ms[fid].title.endswith(" - " + t.money(row["net_pnl"]))
    assert t.money(snap["account"]["equity"]).lstrip("+") in ms["paper-00000007"].body


def test_brackets_and_signal_are_left_out_when_missing(root: Path) -> None:
    """Nothing is invented: no stop/TP rows and no decision → those lines are simply absent."""
    from src.dashboard.reader import connect_ro

    t = tb()
    j = open_journal(root)
    j.write(ModeTransition(ts=DAY0, from_mode=Mode.PREFLIGHT, to_mode=Mode.PAPER_RUNNING, reason="ok"))
    order(j, "lone", uuid4(), "ETH", "entry", "sell", 1.0)
    fill(j, 1, "lone", "ETH", "sell", 1.0, 3_000.0, DAY0 + timedelta(minutes=1))
    j.close_sync()
    conn = connect_ro(root / "data" / "journal.sqlite3")
    try:
        b = t.pending(conn, _start(t), limit=10)
        m = t.render_fill(b.fills[0], t.build_context(conn, make_reader(root), b.fills, t.label(conn)))
    finally:
        conn.close()
    assert m.title == "PAPER - ETH SHORT opened"
    assert "stop" not in m.body and "TP" not in m.body and "signal" not in m.body


def test_second_fill_of_an_entry_order_is_added(root: Path) -> None:
    from src.dashboard.reader import connect_ro

    t = tb()
    j = open_journal(root)
    did = uuid4()
    j.write(make_decision(decision_id=did, symbol="BTC", as_of_ts=DAY0, decision_ts=DAY0))
    order(j, "e", did, "BTC", "entry", "buy", 0.2)
    fill(j, 1, "e", "BTC", "buy", 0.1, 50_000.0, DAY0 + timedelta(seconds=1))
    fill(j, 2, "e", "BTC", "buy", 0.1, 50_010.0, DAY0 + timedelta(seconds=2))
    fill(j, 3, "orphan", "BTC", "buy", 0.1, 50_020.0, DAY0 + timedelta(seconds=3))   # no order row at all
    j.close_sync()
    conn = connect_ro(root / "data" / "journal.sqlite3")
    try:
        b = t.pending(conn, _start(t), limit=10)
        ctx = t.build_context(conn, make_reader(root), b.fills, t.label(conn))
        titles = [t.render_fill(f, ctx).title for f in b.fills]
    finally:
        conn.close()
    assert titles == ["MODE? - BTC LONG opened", "MODE? - BTC LONG added", "MODE? - BTC fill (buy)"]


def test_confidence_is_never_called_a_probability(db: sqlite3.Connection, populated: dict[str, Any]) -> None:
    for m in _messages(populated["root"], db).values():
        assert "p_cal" not in m.body and "prob" not in m.body.lower() and "p=" not in m.body


def test_titles_are_ascii_and_bodies_small(db: sqlite3.Connection, populated: dict[str, Any]) -> None:
    for m in _messages(populated["root"], db).values():
        assert m.title.isascii() and len(m.title) <= 120
        assert len(m.body.encode("utf-8")) <= 1024


# ---------------------------------------------------------------- mode messages
def _mode(t, a: str, b: str, reason: str = "why"):
    return t.ModeEvent(id=1, ts="2026-12-05T14:03:11+00:00", from_mode=a, to_mode=b, reason=reason)


@pytest.mark.parametrize("a,b,priority,title", [
    ("PAPER_RUNNING", "HALTED", "5", "PAPER - trader HALTED"),
    ("PREFLIGHT", "REFUSED", "5", "PAPER - trader REFUSED"),
    ("PAPER_RUNNING", "DEGRADED", "4", "PAPER - trader DEGRADED"),
    ("PAPER_RUNNING", "REDUCE_ONLY", "4", "PAPER - trader REDUCE_ONLY"),
    ("PAPER_RUNNING", "PAUSED_DAILY", "4", "PAPER - trader PAUSED_DAILY"),
    ("PREFLIGHT", "PAPER_RUNNING", "3", "PAPER - trader started"),
    ("DEGRADED", "PAPER_RUNNING", "3", "PAPER - trader resumed"),
])
def test_mode_messages(a: str, b: str, priority: str, title: str) -> None:
    t = tb()
    m = t.render_mode(_mode(t, a, b, "G0_KILL_SWITCH"), "PAPER")
    assert (m.title, m.priority) == (title, priority)
    assert "G0_KILL_SWITCH" in m.body and "2026-12-05 14:03:11Z" in m.body


def test_boot_to_preflight_is_not_sent() -> None:
    t = tb()
    assert t.render_mode(_mode(t, "BOOT", "PREFLIGHT"), "PAPER") is None


def test_mode_reason_is_one_short_line() -> None:
    t = tb()
    m = t.render_mode(_mode(t, "PAPER_RUNNING", "HALTED", "x\n" * 500), "PAPER")
    assert len(m.body.encode("utf-8")) <= 1024 and m.title.isascii()


# ---------------------------------------------------------------- burst summary (T3)
def test_summary_replaces_a_burst_and_jumps_to_the_anchor(db: sqlite3.Connection, populated: dict[str, Any]) -> None:
    t = tb()
    msg, cur = t.summarize(db, _start(t), make_reader(populated["root"]), "PAPER")
    assert cur == t.anchor(db)
    assert msg.title == "PAPER - 8 events while alerts were behind"
    assert "7 fills on BTC, ETH" in msg.body
    assert "3 trades closed (1 at the stop), net -$174.88" in msg.body
    assert "latest mode PAPER_RUNNING" in msg.body
    assert msg.priority == "4"                                   # review M4: a stop-out in the backlog is high
    assert msg.title.isascii() and len(msg.body.encode("utf-8")) <= 1024


def test_summary_counts_only_events_after_the_cursor(db: sqlite3.Connection, populated: dict[str, Any]) -> None:
    t = tb()
    f4 = t.pending(db, _start(t), limit=20).fills[3]
    msg, _ = t.summarize(db, t.Cursor(fill_seq=f4.seq, mode_id=1), make_reader(populated["root"]), "PAPER")
    assert msg.title == "PAPER - 3 events while alerts were behind"
    assert "3 fills on BTC" in msg.body and "1 trade closed, net -$85.60" in msg.body
    assert "latest mode" not in msg.body


def test_summary_with_a_halt_is_urgent(root: Path) -> None:
    from src.dashboard.reader import connect_ro

    t = tb()
    j = open_journal(root)
    write_three_trades(j)
    j.write(ModeTransition(ts=NOW, from_mode=Mode.PAPER_RUNNING, to_mode=Mode.HALTED, reason="G0_KILL_SWITCH"))
    j.write(ModeTransition(ts=NOW, from_mode=Mode.HALTED, to_mode=Mode.HALTED, reason="still"))
    j.close_sync()
    conn = connect_ro(root / "data" / "journal.sqlite3")
    try:
        msg, _ = t.summarize(conn, _start(t), make_reader(root), "PAPER")
    finally:
        conn.close()
    assert msg.priority == "5" and "HALTED" in msg.body


# ---------------------------------------------------------------- helpers
@pytest.mark.parametrize("v,s", [(19.2, "+$19.20"), (-108.48, "-$108.48"), (0.0, "+$0.00"), (12345.678, "+$12,345.68")])
def test_money(v: float, s: str) -> None:
    assert tb().money(v) == s


@pytest.mark.parametrize("secs,s", [(30, "<1m"), (59 * 60 + 59, "59m"), (3 * 3600 + 12 * 60, "3h12m"),
                                    (2 * 86400 + 3 * 3600, "2d3h")])
def test_held(secs: int, s: str) -> None:
    assert tb().held(secs) == s


def test_watching_and_reanchored_lines() -> None:
    t = tb()
    a = t.Cursor(fill_seq=7, mode_id=1, fill_id="paper-00000007", fill_ts="2026-12-05T03:40:00+00:00")
    w, r = t.render_watching(a, "PAPER"), t.render_reanchored(a, "PAPER")
    assert w.title == "PAPER - trade alerts on" and "2026-12-05 03:40:00Z" in w.body
    assert r.title == "PAPER - journal changed, alerts re-anchored" and r.priority == "4"


def test_module_writes_nothing_but_its_cursor() -> None:
    """T2: AST: the only file writes in the module are the cursor's tmp file + os.replace."""
    import ast

    src = (Path(__file__).resolve().parents[2] / "src" / "ops" / "tradebot.py").read_text(encoding="utf-8")
    calls = [n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call)]
    names = {(c.func.attr if isinstance(c.func, ast.Attribute) else getattr(c.func, "id", "")) for c in calls}
    assert not names & {"unlink", "remove", "rmdir", "rename", "write_bytes", "touch", "rmtree"}
    assert sum(1 for c in calls if getattr(c.func, "id", "") == "open") == 1                 # the cursor tmp file


# ---------------------------------------------------------------- Phase-5 review fixes
def _raw_journal(root: Path) -> sqlite3.Connection:
    return sqlite3.connect(root / "data" / "journal.sqlite3")


def test_a_rejected_stop_is_never_shown_as_protection(root: Path) -> None:
    """Review M2: a failed submit is journaled with leg 'stop' and status 'rejected'."""
    from src.dashboard.reader import connect_ro

    t = tb()
    j = open_journal(root)
    did = uuid4()
    j.write(make_decision(decision_id=did, symbol="BTC", as_of_ts=DAY0, decision_ts=DAY0))
    order(j, "e", did, "BTC", "entry", "buy", 0.1)
    j.record_order("s", did, "stop", "rejected", {"leg": "stop", "trigger_px": 49_000.0, "error": "Timeout()"})
    order(j, "tp", did, "BTC", "tp", "sell", 0.1, limit=52_000.0)
    fill(j, 1, "e", "BTC", "buy", 0.1, 50_000.0, DAY0 + timedelta(seconds=1))
    j.close_sync()
    conn = connect_ro(root / "data" / "journal.sqlite3")
    try:
        b = t.pending(conn, _start(t), limit=10)
        m = t.render_fill(b.fills[0], t.build_context(conn, make_reader(root), b.fills, "PAPER"))
    finally:
        conn.close()
    assert m.title == "PAPER - BTC LONG opened - STOP REJECTED" and m.priority == "4"
    assert "stop REJECTED" in m.body and "49,000" not in m.body and "TP 52,000.00" in m.body


def test_an_unparseable_fill_row_is_sent_as_unreadable(populated: dict[str, Any]) -> None:
    """Review I1: one bad row never raises and never blocks the queue."""
    from src.dashboard.reader import connect_ro

    t = tb()
    root = populated["root"]
    raw = _raw_journal(root)
    raw.execute("INSERT INTO fills VALUES ('paper-00000008', 'zz', 'BTC', '2026-12-05T05:00:00+00:00', '{\"x\": 1}')")
    raw.commit()
    raw.close()
    conn = connect_ro(root / "data" / "journal.sqlite3")
    try:
        b = t.pending(conn, t.Cursor(fill_seq=7, mode_id=1), limit=10)
        (bad,) = b.fills
        m = t.render_fill(bad, t.build_context(conn, make_reader(root), b.fills, "PAPER"))
    finally:
        conn.close()
    assert bad.readable is False and m.title == "PAPER - fill paper-00000008 unreadable" and m.priority == "4"


def test_exits_without_round_trips_say_pnl_unavailable(db: sqlite3.Connection, populated: dict[str, Any],
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    t = tb()
    reader = make_reader(populated["root"])

    def boom(_db: Any) -> Any:
        raise KeyError("net_pnl")
    monkeypatch.setattr(reader, "closed_trades", boom)
    b = t.pending(db, _start(t), limit=50)
    ctx = t.build_context(db, reader, b.fills, "PAPER")
    m = {f.fill_id: t.render_fill(f, ctx) for f in b.fills}
    assert m["paper-00000004"].title == "PAPER - ETH SHORT exit fill (stop) - P&L unavailable"
    assert m["paper-00000004"].priority == "4"
    msg, _ = t.summarize(db, _start(t), reader, "PAPER")
    assert "P&L unavailable" in msg.body


def test_corrupt_cursor_file_is_reported_loudly(populated: dict[str, Any]) -> None:
    """Review M5: a cursor that existed but cannot be read is not a quiet first start."""
    t = tb()
    root = populated["root"]
    (root / "ops").mkdir()
    (root / "ops" / "tradebot.json").write_text("{garbage", encoding="utf-8")
    sent: list[tuple[str, str]] = []

    def sender(url: str, token: str, title: str, body: str, priority: str, **_: Any) -> str:
        sent.append((title, priority))
        return "ok"
    cfg = t.Config.from_env(_env(root), root)
    assert t.run(cfg, sender=sender, sleep=lambda s: None, max_polls=2) == 0
    assert sent == [("PAPER - cursor lost, alerts re-anchored", "4")]
