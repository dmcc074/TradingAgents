"""W8 trade notifier (specs/11, specs/12): every paper entry/exit and trading mode change, pushed to the phone.

    python -m src.ops.tradebot

A separate process, outside the hot path: it polls the trader's journal READ-ONLY and publishes plain-text ntfy
messages to its own topic (``ta-trades``). It never imports the trading stack, never writes anything but its own
cursor file, and the trader never waits on it. Exit P&L comes from the dashboard's own arithmetic
(``DashboardReader.closed_trades``), so the phone and the page never disagree. Every message is labelled PAPER or
LIVE from the trader's own mode record, never from configuration.

Pure core: configuration, cursor, journal reads and rendering. The polling loop and entry point follow (specs/12 T4).
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Union

from src.dashboard.reader import DashboardConfig, DashboardReader, load_config
from src.ops.ntfy import check_url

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
