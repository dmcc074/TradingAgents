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
cursor cannot be saved: these need a human, so the unit stops and OnFailure= alerts. A crash exits 1 (restarted).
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
    fill_id: str
    client_order_id: str
    ts: str                        # the journal's fills.ts (UTC ISO): the cursor's order key with fill_id
    symbol: str
    side: str
    qty: float
    price: float
    fee: float
    liquidity: str
    leg: str | None                # None when the fill has no order row
    decision_id: str | None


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
    """Everything at or before (fill_ts, fill_id) and mode id ``mode_id`` has been sent (or deliberately skipped).

    Fills are keyed by (ts, fill_id), not rowid: the fills table has a TEXT primary key, so its rowid is not stable
    across VACUUM. Journal timestamps are UTC ISO strings, so text order is time order."""
    fill_ts: str
    fill_id: str
    mode_id: int

    def advance(self, ev: Event) -> "Cursor":
        if isinstance(ev, FillEvent):
            return replace(self, fill_ts=ev.ts, fill_id=ev.fill_id)
        return replace(self, mode_id=max(self.mode_id, ev.id))

    @classmethod
    def load(cls, path: Path) -> "Cursor | None":
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(d, dict):
            return None
        ts, fid, mid = d.get("fill_ts"), d.get("fill_id"), d.get("mode_id")
        if not (isinstance(ts, str) and isinstance(fid, str) and type(mid) is int and mid >= 0):
            return None
        return cls(fill_ts=ts, fill_id=fid, mode_id=mid)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"fill_ts": self.fill_ts, "fill_id": self.fill_id, "mode_id": self.mode_id}, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)


START = Cursor(fill_ts="", fill_id="", mode_id=0)


# ---------------------------------------------------------------- reading the journal
_AFTER = "(f.ts > ? OR (f.ts = ? AND f.fill_id > ?))"


@dataclass(frozen=True)
class Batch:
    fills: list[FillEvent]
    modes: list[ModeEvent]
    truncated: bool                # more than `limit` events pending: the caller sends a summary instead

    def events(self) -> list[Event]:
        """Fills and mode changes in time order; at the same instant a fill reads before the mode change."""
        keyed: list[tuple[tuple[str, int, str], Event]] = [((f.ts, 0, f.fill_id), f) for f in self.fills]
        keyed += [((m.ts, 1, f"{m.id:012d}"), m) for m in self.modes]
        return [e for _, e in sorted(keyed, key=lambda kv: kv[0])]


def pending(db: sqlite3.Connection, cursor: Cursor, limit: int) -> Batch:
    rows = db.execute(
        "SELECT f.fill_id, f.client_order_id, f.ts, f.json, o.leg, o.decision_id FROM fills f "
        f"LEFT JOIN orders o ON o.client_order_id = f.client_order_id WHERE {_AFTER} "
        "ORDER BY f.ts, f.fill_id LIMIT ?", (cursor.fill_ts, cursor.fill_ts, cursor.fill_id, limit + 1)).fetchall()
    fills = []
    for fid, cid, ts, raw, leg, did in rows:
        d = json.loads(raw)
        fills.append(FillEvent(fill_id=fid, client_order_id=cid, ts=ts, symbol=d["symbol"], side=d["side"],
                               qty=float(d["qty"]), price=float(d["price"]), fee=float(d["fee"]),
                               liquidity=d.get("liquidity", "?"), leg=leg, decision_id=did))
    modes = [ModeEvent(id=i, ts=ts, from_mode=a, to_mode=b, reason=r) for i, ts, a, b, r in db.execute(
        "SELECT id, ts, from_mode, to_mode, reason FROM mode_transitions WHERE id > ? ORDER BY id LIMIT ?",
        (cursor.mode_id, limit + 1))]
    return Batch(fills=fills, modes=modes, truncated=len(fills) + len(modes) > limit)


def anchor(db: sqlite3.Connection) -> Cursor:
    """The newest event in the journal: start here instead of replaying history."""
    row = db.execute("SELECT ts, fill_id FROM fills ORDER BY ts DESC, fill_id DESC LIMIT 1").fetchone()
    mid = db.execute("SELECT MAX(id) FROM mode_transitions").fetchone()[0]
    return Cursor(fill_ts=row[0] if row else "", fill_id=row[1] if row else "", mode_id=int(mid or 0))


def moved_backwards(db: sqlite3.Connection, cursor: Cursor) -> bool:
    """True when the cursor is ahead of the journal (e.g. restored from a backup)."""
    a = anchor(db)
    return (cursor.fill_ts, cursor.fill_id) > (a.fill_ts, a.fill_id) or cursor.mode_id > a.mode_id


def label(db: sqlite3.Connection) -> str:
    """PAPER or LIVE from the trader's own latest *_RUNNING transition; ``MODE?`` when there is none (never guessed)."""
    row = db.execute("SELECT to_mode FROM mode_transitions WHERE to_mode IN (?, ?) ORDER BY id DESC LIMIT 1",
                     RUNNING).fetchone()
    return {"PAPER_RUNNING": "PAPER", "LIVE_RUNNING": "LIVE"}.get(row[0], "MODE?") if row else "MODE?"


# ---------------------------------------------------------------- render context
@dataclass
class Context:
    label: str
    brackets: dict[str, dict[str, float]]            # decision_id → {"stop": px, "tp": px} (only those found)
    signals: dict[str, tuple[str, float]]            # decision_id → (source, confidence)
    first_fill: dict[str, str]                       # entry client_order_id → its first fill_id
    closed: dict[str, dict[str, Any]]                # exit fill_id → round trip (dashboard arithmetic)
    account: dict[str, Any] | None                   # dashboard account block, when an exit is in the batch


def _marks(n: int) -> str:
    return ",".join("?" * n)


def build_context(db: sqlite3.Connection, reader: DashboardReader, fills: list[FillEvent], lbl: str) -> Context:
    dids = sorted({f.decision_id for f in fills if f.decision_id})
    brackets: dict[str, dict[str, float]] = {}
    signals: dict[str, tuple[str, float]] = {}
    if dids:
        for did, leg, raw in db.execute(f"SELECT decision_id, leg, json FROM orders WHERE decision_id IN "
                                        f"({_marks(len(dids))}) AND leg IN ('stop', 'tp')", dids):
            px = json.loads(raw).get("trigger_px" if leg == "stop" else "limit_px")
            if isinstance(px, (int, float)) and px > 0:
                brackets.setdefault(did, {})[leg] = float(px)
        for did, source, conf in db.execute(f"SELECT decision_id, source, confidence FROM decisions WHERE "
                                            f"decision_id IN ({_marks(len(dids))})", dids):
            signals[did] = (str(source), float(conf))
    cids = sorted({f.client_order_id for f in fills if f.leg == "entry"})
    first_fill: dict[str, str] = {}
    if cids:
        for cid, fid in db.execute(f"SELECT client_order_id, fill_id FROM fills WHERE client_order_id IN "
                                   f"({_marks(len(cids))}) ORDER BY ts, fill_id", cids):
            first_fill.setdefault(cid, fid)
    closed: dict[str, dict[str, Any]] = {}
    account = None
    if any(f.leg in EXIT_LEGS for f in fills):
        closed = {t["exit_fill_id"]: t for t in reader.closed_trades(db) if t.get("exit_fill_id")}
        account = _account(reader)
    return Context(label=lbl, brackets=brackets, signals=signals, first_fill=first_fill, closed=closed,
                   account=account)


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
    core = f"{qty(f.qty)} @ {px(f.price)} ({f.liquidity}) · fee {usd(f.fee)}"
    tail = f"fill {f.fill_id}"
    if f.leg == "entry":
        side = "LONG" if f.side == "buy" else "SHORT"
        if ctx.first_fill.get(f.client_order_id, f.fill_id) != f.fill_id:
            return Message(f"{ctx.label} - {f.symbol} {side} added", f"{core}\n{tail}", P_DEFAULT, "heavy_plus_sign")
        lines = [core]
        b = ctx.brackets.get(f.decision_id or "", {})
        bl = [s for s in ((f"stop {px(b['stop'])}" if "stop" in b else ""),
                          (f"TP {px(b['tp'])}" if "tp" in b else "")) if s]
        if bl:
            lines.append(" · ".join(bl))
        sig = ctx.signals.get(f.decision_id or "")
        if sig:
            lines.append(f"signal {sig[0]}, conf {sig[1]:.2f}")        # Jev dispersion, never a probability
        lines.append(tail)
        tag = "chart_with_upwards_trend" if side == "LONG" else "chart_with_downwards_trend"
        return Message(f"{ctx.label} - {f.symbol} {side} opened", "\n".join(lines), P_DEFAULT, tag)
    if f.leg in EXIT_LEGS:
        t = ctx.closed.get(f.fill_id)
        if t is None:
            side = "LONG" if f.side == "sell" else "SHORT"
            return Message(f"{ctx.label} - {f.symbol} {side} reduced ({f.leg})", f"{core}\n{tail}", P_DEFAULT,
                           "scissors")
        return _closed(f, t, ctx)
    return Message(f"{ctx.label} - {f.symbol} fill ({f.side})", f"{core}\n{tail}", P_DEFAULT, "grey_question")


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
    for fid, sym in db.execute(f"SELECT f.fill_id, f.symbol FROM fills f WHERE {_AFTER} AND "
                               "(f.ts < ? OR (f.ts = ? AND f.fill_id <= ?))",
                               (cursor.fill_ts, cursor.fill_ts, cursor.fill_id, a.fill_ts, a.fill_ts, a.fill_id)):
        fids.append(fid)
        symbols.add(sym)
    modes = db.execute("SELECT to_mode, reason FROM mode_transitions WHERE id > ? AND id <= ? ORDER BY id",
                       (cursor.mode_id, a.mode_id)).fetchall()
    in_range = set(fids)
    closed = [t for t in reader.closed_trades(db) if t.get("exit_fill_id") in in_range] if fids else []
    lines = []
    if fids:
        lines.append(f"{len(fids)} fill{'s' if len(fids) != 1 else ''} on {', '.join(sorted(symbols))}")
    if closed:
        net = sum(float(t["net_pnl"]) for t in closed)
        lines.append(f"{len(closed)} trade{'s' if len(closed) != 1 else ''} closed, net {money(net)}")
    priority = P_DEFAULT
    if modes:
        to = [m for m, _ in modes]
        lines.append(f"latest mode {to[-1]} ({one_line(modes[-1][1], 120)})")
        hit = sorted(set(to) & set(URGENT_MODES + HIGH_MODES) - {to[-1]})
        if hit:
            lines.append("also: " + ", ".join(hit))
        priority = P_URGENT if set(to) & set(URGENT_MODES) else P_HIGH if set(to) & set(HIGH_MODES) else P_DEFAULT
    lines.append("details on the dashboard")
    n = len(fids) + len(modes)
    return Message(f"{lbl} - {n} events while alerts were behind", "\n".join(lines), priority, "inbox_tray"), a


def render_watching(c: Cursor, lbl: str) -> Message:
    since = f"after fill {c.fill_id} ({zts(c.fill_ts)})" if c.fill_id else "the start (no fills yet)"
    return Message(f"{lbl} - trade alerts on", f"watching from {since}", P_LOW, "eyes")


def render_reanchored(c: Cursor, lbl: str) -> Message:
    since = f"after fill {c.fill_id} ({zts(c.fill_ts)})" if c.fill_id else "the start (no fills yet)"
    return Message(f"{lbl} - journal changed, alerts re-anchored",
                   f"the saved position was ahead of the journal (restored from a backup?)\nwatching from {since}",
                   P_HIGH, "warning")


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
        self.failures = 0
        self.note: str | None = None

    def _note(self, note: str | None) -> None:
        if note != self.note and note is not None:
            _log(note)
        self.note = note

    def _send(self, m: Message) -> bool:
        res = self.sender(self.cfg.topic_url, self.cfg.token, m.title, m.body, m.priority, tags=m.tags,
                          log_prefix=LOG)
        if res == "rejected":
            _log("token rejected by ntfy (HTTP 401/403); stopping")
            raise _Stop(2)
        if res != "ok":
            return False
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
            if not self._send(render_watching(a, lbl)):
                return False
            self._commit(a)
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
