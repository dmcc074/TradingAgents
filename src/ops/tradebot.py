"""W8 trade notifier (specs/11, specs/12): every paper entry/exit and trading mode change, pushed to the phone.

    python -m src.ops.tradebot

A separate process, outside the hot path: it polls the trader's journal READ-ONLY and publishes plain-text ntfy
messages to its own topic (``ta-trades``). It never imports the trading stack, never writes anything but its own
cursor file, and the trader never waits on it. Exit P&L comes from the dashboard's own arithmetic
(``DashboardReader.closed_trades``), so the phone and the page never disagree. Every message is labelled PAPER or
LIVE from the trader's own mode record, never from configuration.

Delivery is at-least-once: the cursor file moves only after ntfy accepted a message, so a crash between sending
and saving can repeat one message (its fill id makes the repeat recognisable). While ntfy is down, events wait in
the journal and the loop backs off 5/10/20/60 s; a backlog larger than TA_TRADES_BURST_MAX becomes one summary.

Exit codes: 0 = unconfigured (no TA_TRADES_TOKEN), 2 = bad configuration, token rejected (HTTP 401/403) or the
cursor cannot be saved: these need a human, so the unit stops and OnFailure= alerts. An unparseable journal row is
sent as an "unreadable" alert and never blocks the queue; a message ntfy refuses for good (4xx) is skipped and noted
in the next one. Anything else unexpected crashes the process (exit 1): systemd restarts it, and the unit's start
limit turns a crash loop into a failed unit, which fires OnFailure= (review I1).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
import sys
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Union

from src.common.config import project_root
from src.dashboard.reader import DashboardConfig, DashboardReader, connect_ro, load_config
from src.ops.ntfy import SendResult, check_url, publish

DEFAULT_URL = "http://127.0.0.1:8090"
DEFAULT_STATE_DIR = "/var/lib/tradingagents/ops"
DEFAULT_TOPIC = "ta-trades"
LOG = "ta-tradebot"
TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
REASON_MAX = 300

RUNNING = ("PAPER_RUNNING", "LIVE_RUNNING")
URGENT_MODES = ("HALTED", "REFUSED")
HIGH_MODES = ("DEGRADED", "REDUCE_ONLY", "PAUSED_DAILY")
EXIT_LEGS = ("stop", "tp", "exit")
P_DEFAULT, P_HIGH, P_URGENT, P_LOW = "3", "4", "5", "2"


# ---------------------------------------------------------------- configuration
@dataclass(frozen=True)
class Config:
    url: str
    token: str = field(repr=False)
    topic: str
    poll_s: float
    burst_max: int
    state_path: Path
    dash: DashboardConfig

    @property
    def topic_url(self) -> str:
        return f"{self.url}/{self.topic}"

    @classmethod
    def from_env(cls, env: Mapping[str, str], root: Path) -> "Config | None":
        """``None`` when TA_TRADES_TOKEN is unset (opt-in). Any other bad value raises ValueError."""
        token = env.get("TA_TRADES_TOKEN", "").strip()
        if not token:
            return None
        url = check_url(env.get("TA_NTFY_URL", "").strip() or DEFAULT_URL)
        topic = env.get("TA_TRADES_TOPIC", "").strip() or DEFAULT_TOPIC
        if not TOPIC_RE.match(topic):
            raise ValueError("TA_TRADES_TOPIC must be 1-64 of A-Z a-z 0-9 _ -")
        poll_s = float(env.get("TA_TRADES_POLL_S", "").strip() or 5)
        if not (math.isfinite(poll_s) and 2 <= poll_s <= 60):
            raise ValueError("TA_TRADES_POLL_S must be between 2 and 60 seconds")
        burst_max = int(env.get("TA_TRADES_BURST_MAX", "").strip() or 10)
        if not 1 <= burst_max <= 50:
            raise ValueError("TA_TRADES_BURST_MAX must be between 1 and 50")
        state_dir = Path(env.get("TA_OPS_STATE_DIR", "").strip() or DEFAULT_STATE_DIR)
        return cls(url=url, token=token, topic=topic, poll_s=poll_s, burst_max=burst_max,
                   state_path=state_dir / "tradebot.json", dash=load_config(env, root))


# ---------------------------------------------------------------- events
@dataclass(frozen=True)
class FillEvent:
    seq: int                       # fills.rowid: journal insertion order, the cursor's key (never the clock)
    fill_id: str
    client_order_id: str
    ts: str                        # the journal's fills.ts (display and interleaving only)
    symbol: str
    side: str
    qty: float
    price: float
    fee: float
    liquidity: str
    leg: str | None                # None when the fill has no order row
    decision_id: str | None
    readable: bool = True          # False: the row's JSON could not be parsed (sent as "unreadable", never blocks)


@dataclass(frozen=True)
class ModeEvent:
    id: int
    ts: str
    from_mode: str
    to_mode: str
    reason: str


Event = Union[FillEvent, ModeEvent]


@dataclass(frozen=True)
class Message:
    title: str
    body: str
    priority: str
    tags: str = ""


# ---------------------------------------------------------------- cursor
@dataclass(frozen=True)
class Cursor:
    """Every fill with rowid <= ``fill_seq`` and every mode change with id <= ``mode_id`` has been sent (or skipped
    on purpose). ``fill_id`` / ``fill_ts`` describe that last fill for messages only; they never order anything.

    Fills are keyed by journal insertion order (rowid), not by timestamp: fill timestamps come from the trader's wall
    clock, and a clock stepped backwards would otherwise hide a fill behind the cursor for ever (review M1). Nothing
    VACUUMs the journal; if something ever did and renumbered rows, the cursor would sit ahead of the journal, which
    ``moved_backwards`` turns into a loud re-anchor."""
    fill_seq: int
    mode_id: int
    fill_id: str = ""
    fill_ts: str = ""

    def advance(self, ev: Event) -> "Cursor":
        if isinstance(ev, FillEvent):
            return replace(self, fill_seq=max(self.fill_seq, ev.seq), fill_id=ev.fill_id, fill_ts=ev.ts)
        return replace(self, mode_id=max(self.mode_id, ev.id))

    @classmethod
    def load(cls, path: Path) -> "Cursor | None":
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(d, dict):
            return None
        seq, mid = d.get("fill_seq"), d.get("mode_id")
        fid, ts = d.get("fill_id", ""), d.get("fill_ts", "")
        if not (type(seq) is int and seq >= 0 and type(mid) is int and mid >= 0
                and isinstance(fid, str) and isinstance(ts, str)):
            return None
        return cls(fill_seq=seq, mode_id=mid, fill_id=fid, fill_ts=ts)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"fill_seq": self.fill_seq, "mode_id": self.mode_id, "fill_id": self.fill_id,
                       "fill_ts": self.fill_ts}, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)


START = Cursor(fill_seq=0, mode_id=0)


# ---------------------------------------------------------------- reading the journal
@dataclass(frozen=True)
class Batch:
    fills: list[FillEvent]         # in insertion order
    modes: list[ModeEvent]         # in id order
    truncated: bool                # more than `limit` events pending: the caller sends a summary instead

    def events(self) -> list[Event]:
        """Fills and mode changes interleaved by time for reading, but each list stays in its own commit order, so
        advancing the cursor event by event never jumps over an unsent lower-numbered event (a merge, not a sort).
        At the same instant a fill reads before the mode change."""
        out: list[Event] = []
        i = j = 0
        while i < len(self.fills) or j < len(self.modes):
            if j >= len(self.modes) or (i < len(self.fills) and self.fills[i].ts <= self.modes[j].ts):
                out.append(self.fills[i])
                i += 1
            else:
                out.append(self.modes[j])
                j += 1
        return out


def _fill_event(seq: int, fid: str, cid: str, ts: str, raw: str, leg: str | None, did: str | None) -> FillEvent:
    try:
        d = json.loads(raw)
        return FillEvent(seq=seq, fill_id=fid, client_order_id=cid, ts=ts, symbol=str(d["symbol"]),
                         side=str(d["side"]), qty=float(d["qty"]), price=float(d["price"]), fee=float(d["fee"]),
                         liquidity=str(d.get("liquidity", "?")), leg=leg, decision_id=did)
    except (ValueError, KeyError, TypeError, AttributeError):
        return FillEvent(seq=seq, fill_id=str(fid), client_order_id=str(cid), ts=str(ts), symbol="?", side="?",
                         qty=0.0, price=0.0, fee=0.0, liquidity="?", leg=leg, decision_id=did, readable=False)


def pending(db: sqlite3.Connection, cursor: Cursor, limit: int) -> Batch:
    rows = db.execute(
        "SELECT f.rowid, f.fill_id, f.client_order_id, f.ts, f.json, o.leg, o.decision_id FROM fills f "
        "LEFT JOIN orders o ON o.client_order_id = f.client_order_id WHERE f.rowid > ? "
        "ORDER BY f.rowid LIMIT ?", (cursor.fill_seq, limit + 1)).fetchall()
    fills = [_fill_event(*r) for r in rows]
    modes = [ModeEvent(id=i, ts=ts, from_mode=a, to_mode=b, reason=r) for i, ts, a, b, r in db.execute(
        "SELECT id, ts, from_mode, to_mode, reason FROM mode_transitions WHERE id > ? ORDER BY id LIMIT ?",
        (cursor.mode_id, limit + 1))]
    return Batch(fills=fills, modes=modes, truncated=len(fills) + len(modes) > limit)


def anchor(db: sqlite3.Connection) -> Cursor:
    """The newest event in the journal: start here instead of replaying history."""
    row = db.execute("SELECT rowid, fill_id, ts FROM fills ORDER BY rowid DESC LIMIT 1").fetchone()
    mid = db.execute("SELECT MAX(id) FROM mode_transitions").fetchone()[0]
    if row is None:
        return Cursor(fill_seq=0, mode_id=int(mid or 0))
    return Cursor(fill_seq=int(row[0]), mode_id=int(mid or 0), fill_id=str(row[1]), fill_ts=str(row[2]))


def moved_backwards(db: sqlite3.Connection, cursor: Cursor) -> bool:
    """True when the cursor is ahead of the journal (restored from a backup, or rows renumbered)."""
    a = anchor(db)
    return cursor.fill_seq > a.fill_seq or cursor.mode_id > a.mode_id


def label(db: sqlite3.Connection) -> str:
    """PAPER or LIVE from the trader's own latest *_RUNNING transition; ``MODE?`` when there is none (never guessed)."""
    row = db.execute("SELECT to_mode FROM mode_transitions WHERE to_mode IN (?, ?) ORDER BY id DESC LIMIT 1",
                     RUNNING).fetchone()
    return {"PAPER_RUNNING": "PAPER", "LIVE_RUNNING": "LIVE"}.get(row[0], "MODE?") if row else "MODE?"


# ---------------------------------------------------------------- render context
@dataclass
class Context:
    label: str
    brackets: dict[str, dict[str, float | str]]      # decision_id → {"stop": px | "REJECTED", "tp": …} (found only)
    signals: dict[str, tuple[str, float]]            # decision_id → (source, confidence)
    first_fill: dict[str, str]                       # entry client_order_id → its first fill_id
    closed: dict[str, dict[str, Any]]                # exit fill_id → round trip (dashboard arithmetic)
    account: dict[str, Any] | None                   # dashboard account block, when an exit is in the batch
    pnl_unavailable: bool = False                    # closed_trades failed: exits say so instead of guessing


def _marks(n: int) -> str:
    return ",".join("?" * n)


def build_context(db: sqlite3.Connection, reader: DashboardReader, fills: list[FillEvent], lbl: str) -> Context:
    dids = sorted({f.decision_id for f in fills if f.decision_id})
    brackets: dict[str, dict[str, float | str]] = {}
    signals: dict[str, tuple[str, float]] = {}
    if dids:
        for did, leg, status, raw in db.execute(f"SELECT decision_id, leg, status, json FROM orders WHERE "
                                                f"decision_id IN ({_marks(len(dids))}) AND leg IN ('stop', 'tp')",
                                                dids):
            if status == "rejected":                         # a failed submit is journaled with the same leg
                brackets.setdefault(did, {})[leg] = "REJECTED"
                continue
            try:
                p = json.loads(raw).get("trigger_px" if leg == "stop" else "limit_px")
            except (ValueError, AttributeError):
                continue
            if isinstance(p, (int, float)) and not isinstance(p, bool) and p > 0:
                brackets.setdefault(did, {})[leg] = float(p)
        for did, source, conf in db.execute(f"SELECT decision_id, source, confidence FROM decisions WHERE "
                                            f"decision_id IN ({_marks(len(dids))})", dids):
            signals[did] = (str(source), float(conf))
    cids = sorted({f.client_order_id for f in fills if f.leg == "entry"})
    first_fill: dict[str, str] = {}
    if cids:
        for cid, fid in db.execute(f"SELECT client_order_id, fill_id FROM fills WHERE client_order_id IN "
                                   f"({_marks(len(cids))}) ORDER BY rowid", cids):
            first_fill.setdefault(cid, fid)
    closed: dict[str, dict[str, Any]] = {}
    account = None
    unavailable = False
    if any(f.leg in EXIT_LEGS for f in fills):
        trades = _closed_trades(reader, db)
        unavailable = trades is None
        closed = {t["exit_fill_id"]: t for t in trades or [] if t.get("exit_fill_id")}
        account = _account(reader)
    return Context(label=lbl, brackets=brackets, signals=signals, first_fill=first_fill, closed=closed,
                   account=account, pnl_unavailable=unavailable)


def _closed_trades(reader: DashboardReader, db: sqlite3.Connection) -> list[dict[str, Any]] | None:
    """None when the round trips cannot be rebuilt (a malformed row): alerts still go out, without P&L."""
    try:
        return reader.closed_trades(db)
    except (ValueError, KeyError, TypeError, ZeroDivisionError, AttributeError) as exc:
        _log(f"round trips unavailable ({type(exc).__name__}); exits are sent without P&L")
        return None


def _account(reader: DashboardReader) -> dict[str, Any] | None:
    try:
        acct = reader.snapshot().get("account")
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
        return None
    return acct if isinstance(acct, dict) and acct.get("equity") is not None else None


# ---------------------------------------------------------------- formatting
def money(v: float) -> str:
    v = round(float(v), 2)
    return f"{'-' if v < 0 else '+'}${abs(v):,.2f}"


def usd(v: float) -> str:
    return f"${float(v):,.2f}"


def px(v: float) -> str:
    return f"{v:,.2f}" if abs(v) >= 1 else f"{v:.6g}"


def qty(v: float) -> str:
    return f"{v:.8g}"


def held(seconds: float) -> str:
    s = int(max(0, seconds))
    if s < 60:
        return "<1m"
    if s < 3600:
        return f"{s // 60}m"
    if s < 86400:
        return f"{s // 3600}h{s % 3600 // 60:02d}m"
    return f"{s // 86400}d{s % 86400 // 3600}h"


def zts(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts).strftime("%Y-%m-%d %H:%M:%SZ")
    except ValueError:
        return ts


def one_line(text: str, n: int = REASON_MAX) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


# ---------------------------------------------------------------- rendering
def render_fill(f: FillEvent, ctx: Context) -> Message:
    if not f.readable:
        return Message(f"{ctx.label} - fill {f.fill_id} unreadable",
                       f"the journal row could not be parsed; check the dashboard\nfill {f.fill_id}", P_HIGH,
                       "grey_question")
    core = f"{qty(f.qty)} @ {px(f.price)} ({f.liquidity}) · fee {usd(f.fee)}"
    tail = f"fill {f.fill_id}"
    if f.leg == "entry":
        side = "LONG" if f.side == "buy" else "SHORT"
        if ctx.first_fill.get(f.client_order_id, f.fill_id) != f.fill_id:
            return Message(f"{ctx.label} - {f.symbol} {side} added", f"{core}\n{tail}", P_DEFAULT, "heavy_plus_sign")
        lines = [core]
        b = ctx.brackets.get(f.decision_id or "", {})
        bl = [f"{name} {_bracket(b[leg])}" for leg, name in (("stop", "stop"), ("tp", "TP")) if leg in b]
        if bl:
            lines.append(" · ".join(bl))
        sig = ctx.signals.get(f.decision_id or "")
        if sig:
            lines.append(f"signal {sig[0]}, conf {sig[1]:.2f}")        # Jev dispersion, never a probability
        lines.append(tail)
        tag = "chart_with_upwards_trend" if side == "LONG" else "chart_with_downwards_trend"
        if b.get("stop") == "REJECTED":                       # an unprotected position: say so loudly
            return Message(f"{ctx.label} - {f.symbol} {side} opened - STOP REJECTED", "\n".join(lines), P_HIGH,
                           "warning")
        return Message(f"{ctx.label} - {f.symbol} {side} opened", "\n".join(lines), P_DEFAULT, tag)
    if f.leg in EXIT_LEGS:
        t = ctx.closed.get(f.fill_id)
        if t is None and ctx.pnl_unavailable:
            side = "LONG" if f.side == "sell" else "SHORT"
            return Message(f"{ctx.label} - {f.symbol} {side} exit fill ({f.leg}) - P&L unavailable",
                           f"{core}\nround trips could not be rebuilt; check the dashboard\n{tail}",
                           P_HIGH if f.leg == "stop" else P_DEFAULT, "grey_question")
        if t is None:
            side = "LONG" if f.side == "sell" else "SHORT"
            return Message(f"{ctx.label} - {f.symbol} {side} reduced ({f.leg})", f"{core}\n{tail}", P_DEFAULT,
                           "scissors")
        return _closed(f, t, ctx)
    return Message(f"{ctx.label} - {f.symbol} fill ({f.side})", f"{core}\n{tail}", P_DEFAULT, "grey_question")


def _bracket(v: float | str) -> str:
    return v if isinstance(v, str) else px(v)


def _closed(f: FillEvent, t: dict[str, Any], ctx: Context) -> Message:
    net = float(t["net_pnl"])
    try:
        dur = held((datetime.fromisoformat(t["exit_ts"]) - datetime.fromisoformat(t["entry_ts"])).total_seconds())
    except (KeyError, TypeError, ValueError):
        dur = "?"
    lines = [f"exit {px(t['exit_px'])} · entry {px(t['entry_px'])} · held {dur}",
             f"net {money(net)} after {usd(t['fees'])} fees, {usd(t['slippage'])} slippage"]
    if ctx.account:
        # the account as of sending, not as of this fill: label it so (a batch can hold several exits)
        lines.append(f"now: equity {usd(ctx.account['equity'])} · day {money(ctx.account.get('daily_pnl') or 0.0)}")
    lines.append(f"fill {f.fill_id}")
    title = f"{ctx.label} - {f.symbol} {str(t['side']).upper()} closed ({f.leg}) - {money(net)}"
    return Message(title, "\n".join(lines), P_HIGH if f.leg == "stop" else P_DEFAULT,
                   "moneybag" if net >= 0 else "small_red_triangle_down")


def render_mode(ev: ModeEvent, lbl: str) -> Message | None:
    body = f"reason: {one_line(ev.reason)}\n{zts(ev.ts)}"
    if ev.to_mode in URGENT_MODES:
        return Message(f"{lbl} - trader {ev.to_mode}", body, P_URGENT, "rotating_light")
    if ev.to_mode in HIGH_MODES:
        return Message(f"{lbl} - trader {ev.to_mode}", body, P_HIGH, "warning")
    if ev.to_mode in RUNNING:
        verb = "started" if ev.from_mode == "PREFLIGHT" else "resumed"
        return Message(f"{lbl} - trader {verb}", body, P_DEFAULT, "arrow_forward")
    return None                                                    # BOOT / PREFLIGHT: start-up noise


def summarize(db: sqlite3.Connection, cursor: Cursor, reader: DashboardReader, lbl: str) -> tuple[Message, Cursor]:
    """One message for everything in (cursor, newest]; returns the newest as the new cursor (no flood, T3)."""
    a = anchor(db)
    fids: list[str] = []
    symbols: set[str] = set()
    for fid, sym in db.execute("SELECT fill_id, symbol FROM fills WHERE rowid > ? AND rowid <= ? ORDER BY rowid",
                               (cursor.fill_seq, a.fill_seq)):
        fids.append(fid)
        symbols.add(sym)
    modes = db.execute("SELECT to_mode, reason FROM mode_transitions WHERE id > ? AND id <= ? ORDER BY id",
                       (cursor.mode_id, a.mode_id)).fetchall()
    in_range = set(fids)
    trades = _closed_trades(reader, db) if fids else []
    closed = [t for t in trades or [] if t.get("exit_fill_id") in in_range]
    lines = []
    if fids:
        lines.append(f"{len(fids)} fill{'s' if len(fids) != 1 else ''} on {', '.join(sorted(symbols))}")
    if trades is None:
        lines.append("P&L unavailable (round trips could not be rebuilt)")
    stops = sum(1 for t in closed if t.get("exit_leg") == "stop")
    if closed:
        net = sum(float(t["net_pnl"]) for t in closed)
        extra = f" ({stops} at the stop)" if stops else ""
        lines.append(f"{len(closed)} trade{'s' if len(closed) != 1 else ''} closed{extra}, net {money(net)}")
    priority = P_HIGH if stops else P_DEFAULT
    if modes:
        to = [m for m, _ in modes]
        lines.append(f"latest mode {to[-1]} ({one_line(modes[-1][1], 120)})")
        hit = sorted(set(to) & set(URGENT_MODES + HIGH_MODES) - {to[-1]})
        if hit:
            lines.append("also: " + ", ".join(hit))
        if set(to) & set(URGENT_MODES):
            priority = P_URGENT
        elif set(to) & set(HIGH_MODES):
            priority = P_HIGH
    lines.append("details on the dashboard")
    n = len(fids) + len(modes)
    return Message(f"{lbl} - {n} events while alerts were behind", "\n".join(lines), priority, "inbox_tray"), a


def render_watching(c: Cursor, lbl: str) -> Message:
    since = f"after fill {c.fill_id} ({zts(c.fill_ts)})" if c.fill_id else "the start (no fills yet)"
    return Message(f"{lbl} - trade alerts on", f"watching from {since}", P_LOW, "eyes")


AHEAD = "the saved position was ahead of the journal (restored from a backup?)"
UNREADABLE = "the saved position could not be read; events since the last good one may have been skipped"


def render_reanchored(c: Cursor, lbl: str, why: str = AHEAD) -> Message:
    since = f"after fill {c.fill_id} ({zts(c.fill_ts)})" if c.fill_id else "the start (no fills yet)"
    title = "journal changed" if why == AHEAD else "cursor lost"
    return Message(f"{lbl} - {title}, alerts re-anchored", f"{why}\nwatching from {since}", P_HIGH, "warning")


# ---------------------------------------------------------------- the polling loop
Sender = Callable[..., SendResult]      # same call shape as src.ops.ntfy.publish
BACKOFF_S = (5, 10, 20, 60)


def _log(text: str) -> None:
    print(f"{LOG}: {text}", flush=True)                # flushed: under systemd stdout is not a tty


class _Stop(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


class Bot:
    """One poll per ``step()``. Holds the cursor, the failure count and the last journal note (logged once)."""

    def __init__(self, cfg: Config, sender: Sender) -> None:
        self.cfg = cfg
        self.sender = sender
        self.reader = DashboardReader(cfg.dash)
        self.cursor = Cursor.load(cfg.state_path)
        self.cursor_lost = self.cursor is None and cfg.state_path.exists()     # corrupt, not a first start
        self.failures = 0
        self.undelivered = 0
        self.note: str | None = None

    def _note(self, note: str | None) -> None:
        if note != self.note and note is not None:
            _log(note)
        self.note = note

    def _send(self, m: Message) -> bool:
        """True = move on (delivered, or refused for good and skipped); False = retry this event later."""
        if self.undelivered:
            m = replace(m, body=f"{m.body}\n({self.undelivered} earlier alert(s) refused by ntfy; "
                                f"journalctl -u ta-tradebot)")
        res = self.sender(self.cfg.topic_url, self.cfg.token, m.title, m.body, m.priority, tags=m.tags,
                          log_prefix=LOG)
        if res == "rejected":
            _log("token rejected by ntfy (HTTP 401/403); stopping")
            raise _Stop(2)
        if res == "invalid":                                    # retrying the same request can never succeed
            self.undelivered += 1
            _log(f"ntfy refused the message for good; skipped: {m.title}")
            return True
        if res != "ok":
            return False
        self.undelivered = 0
        _log(f"sent: {m.title}")
        return True

    def _commit(self, c: Cursor) -> None:
        try:
            c.save(self.cfg.state_path)
        except OSError as exc:
            _log(f"cannot save the cursor to {self.cfg.state_path} ({type(exc).__name__}); stopping")
            raise _Stop(2) from None
        self.cursor = c

    def step(self) -> float:
        """Poll once. Returns the seconds to sleep; raises _Stop when a human is needed."""
        try:
            db = connect_ro(self.cfg.dash.journal_path)
        except sqlite3.Error as exc:
            self._note(f"journal not readable ({type(exc).__name__}); retrying")
            return self.cfg.poll_s
        if db is None:
            self._note("journal not available yet (trader not started?); retrying")
            return self.cfg.poll_s
        try:
            delivered = self._deliver(db)
        except sqlite3.Error as exc:
            self._note(f"journal read failed ({type(exc).__name__}); retrying")
            return self.cfg.poll_s
        finally:
            db.close()
        self._note(None)
        if delivered:
            self.failures = 0
            return self.cfg.poll_s
        delay = BACKOFF_S[min(self.failures, len(BACKOFF_S) - 1)]
        self.failures += 1
        _log(f"send failed; retrying in {delay}s (events wait in the journal)")
        return delay

    def _deliver(self, db: sqlite3.Connection) -> bool:
        lbl = label(db)
        if self.cursor is None:                                  # first start: no history replay (T3)
            a = anchor(db)
            msg = render_reanchored(a, lbl, UNREADABLE) if self.cursor_lost else render_watching(a, lbl)
            if not self._send(msg):
                return False
            self._commit(a)
            self.cursor_lost = False
            return True
        if moved_backwards(db, self.cursor):
            a = anchor(db)
            if not self._send(render_reanchored(a, lbl)):
                return False
            self._commit(a)
            return True
        batch = pending(db, self.cursor, self.cfg.burst_max)
        if batch.truncated:
            msg, a = summarize(db, self.cursor, self.reader, lbl)
            if not self._send(msg):
                return False
            self._commit(a)
            return True
        if not batch.fills and not batch.modes:
            return True
        ctx = build_context(db, self.reader, batch.fills, lbl)
        for ev in batch.events():
            m = render_fill(ev, ctx) if isinstance(ev, FillEvent) else render_mode(ev, lbl)
            if m is not None and not self._send(m):
                return False                                     # this event and later ones retry next poll
            self._commit(self.cursor.advance(ev))
        return True


def run(cfg: Config, *, sender: Sender = publish, sleep: Callable[[float], None] = time.sleep,
        max_polls: int | None = None) -> int:
    bot = Bot(cfg, sender)
    polls = 0
    while max_polls is None or polls < max_polls:
        polls += 1
        try:
            delay = bot.step()
        except _Stop as stop:
            return stop.code
        sleep(delay)
    return 0


# ---------------------------------------------------------------- entry point
def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None, *, root: Path | None = None,
         sender: Sender = publish, sleep: Callable[[float], None] = time.sleep, max_polls: int | None = None) -> int:
    argparse.ArgumentParser(prog="python -m src.ops.tradebot", description=__doc__,
                            formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    env = dict(os.environ) if env is None else dict(env)
    root = Path(root) if root is not None else project_root()
    try:
        cfg = Config.from_env(env, root)
    except ValueError as exc:
        _log(f"configuration error: {exc}")
        return 2
    if cfg is None:
        _log("not configured (TA_TRADES_TOKEN unset); nothing sent")
        return 0
    _log(f"watching {cfg.topic_url} every {cfg.poll_s:g}s (journal {cfg.dash.journal_path})")
    return run(cfg, sender=sender, sleep=sleep, max_polls=max_polls)


if __name__ == "__main__":
    sys.exit(main())
