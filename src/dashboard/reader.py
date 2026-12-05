"""Read-only data layer of the monitoring dashboard.

Sources (all written by other processes; this module never writes anything):
- ``<data>/journal.sqlite3``: fills, orders, decisions, outcomes, escalations, mode transitions, wake decisions and
  the trader's restart state (``trader_state``: cash, marks, positions, HWM, ladder tier, day-start equity).
  Opened with SQLite ``mode=ro`` + ``PRAGMA query_only``; a short busy timeout, so a read never waits on the trader.
- ``<data>/recorder/status.json``: recorder heartbeat (written atomically with os.replace, so a plain read is safe).
- The kill-switch file (``KILL_SWITCH_PATH``, resolved against the project root).

Closed trades are rebuilt from fills with the same average-cost arithmetic as ``src/execution/portfolio.py`` (that
module is not imported: the dashboard stays outside the execution stack). Every section degrades independently: a
missing journal, table or file yields an empty section plus an entry in ``errors``, never an exception.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping

from src.common.config import load_toml, resolve_execution_mode

UTC = timezone.utc
JEV_ORIGIN = "shadow:jev"              # outcomes origin of Jev decisions (src/review/nightly_postmortem.py)
TRADES_LIMIT = 50
EQUITY_POINTS_MAX = 240
ESCALATIONS_LIMIT = 10
TELEMETRY_WINDOW = timedelta(hours=24)
BRIER_LOOKBACK = timedelta(days=30)
RECORDER_STALE_S = 120                 # same threshold as `python -m src.main --status`
TRADER_STALE_S = 600                   # the trader persists state / wake decisions at every 5-minute bar close
_ATTENTION_MODES = {"HALTED", "REFUSED", "DEGRADED", "REDUCE_ONLY", "PAUSED_DAILY", "BOOT", "PREFLIGHT"}


# ----------------------------------------------------------------------------- configuration
@dataclass(frozen=True)
class DashboardConfig:
    journal_path: Path
    recorder_status_path: Path
    kill_switch_path: Path
    execution_mode: str                  # "PAPER" | "LIVE" (what EXECUTION_MODE resolves to)
    starting_equity: float
    cost_profile: str
    exit_cost_frac: float                # exit fee + slippage: equity is the LIQUIDATION value, as the L8 ladder sees it
    slippage_frac: float
    daily_loss_limit: float = 0.03
    caution_daily_loss: float = 0.02
    dd_step_down: float = 0.05
    dd_reduce_only: float = 0.10
    dd_halt: float = 0.15


def _anchored(value: str | None, root: Path, default: str) -> Path:
    p = Path(value) if value else Path(default)
    return p if p.is_absolute() else (root / p)


def load_config(env: Mapping[str, str], root: Path) -> DashboardConfig:
    """Same path rules as the trader (src/common/config.py): relative paths resolve against the project root."""
    root = Path(root).resolve()
    data = _anchored(env.get("TA_DATA_DIR"), root, "data")
    risk = load_toml(root / "config" / "risk_limits.toml").get("risk", {})
    trader = load_toml(root / "config" / "trader.toml").get("trader", {})
    profile_name = env.get("TA_COST_PROFILE", "uk_spot_market")
    prof = load_toml(root / "config" / "cost_profiles.toml").get("profile", {}).get(profile_name, {})
    slip_bp = float(prof.get("slippage_bp", 0.0))
    exit_liq = prof.get("exit_liquidity", "taker")
    exit_fee_bp = float(prof.get("maker_bp" if exit_liq == "maker" else "taker_bp", 0.0))
    return DashboardConfig(
        journal_path=data / "journal.sqlite3",
        recorder_status_path=data / "recorder" / "status.json",
        kill_switch_path=_anchored(env.get("KILL_SWITCH_PATH"), root, "KILL_SWITCH"),
        execution_mode=resolve_execution_mode(env).value.upper(),
        starting_equity=float(trader.get("starting_equity", 10_000.0)),
        cost_profile=profile_name,
        exit_cost_frac=(exit_fee_bp + slip_bp) / 1e4,
        slippage_frac=slip_bp / 1e4,
        daily_loss_limit=float(risk.get("daily_loss_limit", 0.03)),
        caution_daily_loss=float(risk.get("caution_daily_loss", 0.02)),
        dd_step_down=float(risk.get("dd_step_down", 0.05)),
        dd_reduce_only=float(risk.get("dd_reduce_only", 0.10)),
        dd_halt=float(risk.get("dd_halt", 0.15)),
    )


# ----------------------------------------------------------------------------- read-only access
def connect_ro(path: Path) -> sqlite3.Connection | None:
    """Open ``path`` read-only, or return None if it does not exist. Never creates or modifies a file.

    While the trader runs, its WAL connection keeps ``-wal``/``-shm`` beside the journal and a ``mode=ro`` reader
    joins them without writing anything. With no ``-wal`` file no writer is open (the last close checkpoints and
    deletes it); a ``mode=ro`` open would then CREATE ``-wal``/``-shm`` (or fail under ProtectSystem=strict), so the
    file is opened ``immutable=1`` instead: correct because nothing is writing it. If a writer starts during that
    millisecond read, the read fails with an sqlite3 error and that poll reports a section error.
    """
    path = Path(path)
    if not path.is_file():
        return None
    base = path.resolve().as_uri()
    candidates = [base + "?mode=ro"]
    if not Path(str(path) + "-wal").exists():
        candidates.insert(0, base + "?mode=ro&immutable=1")
    last: Exception | None = None
    for uri in candidates:
        try:
            db = sqlite3.connect(uri, uri=True, timeout=0.25, isolation_level=None, check_same_thread=False)
            try:
                db.execute("PRAGMA query_only = ON")
                db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()   # force the open now
            except sqlite3.Error:
                db.close()
                raise
            return db
        except sqlite3.Error as exc:
            last = exc
    raise sqlite3.OperationalError(f"cannot open {path.name} read-only: {last}")


def read_json_file(path: Path) -> dict[str, Any] | None:
    """Plain, lock-free read of a small JSON file written atomically by another process."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.loads(fh.read(65_536))
    except FileNotFoundError:
        return None
    return data if isinstance(data, dict) else None


# ----------------------------------------------------------------------------- helpers
def _parse_ts(v: Any) -> datetime | None:
    if not v:
        return None
    try:
        ts = datetime.fromisoformat(str(v))
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def _r(v: float | None, nd: int = 2) -> float | None:
    return None if v is None else round(float(v), nd)


def _iso(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat()


# ----------------------------------------------------------------------------- trades from fills
@dataclass
class _Open:
    qty: float = 0.0                    # signed: + long, − short
    avg_px: float = 0.0
    fees_open: float = 0.0              # entry fees still attributed to the open quantity
    trade: dict[str, Any] | None = None


def rebuild_trades(fills: Iterable[dict[str, Any]], slippage_frac: float) -> list[dict[str, Any]]:
    """Round-trip trades (flat → flat per symbol), oldest first. Each fill dict carries the FillRecord fields plus
    ``leg`` and ``decision_id`` of its order. P&L arithmetic mirrors Portfolio.apply_fill exactly."""
    book: dict[str, _Open] = {}
    out: list[dict[str, Any]] = []
    for f in fills:
        sym, qty, px, fee = f["symbol"], float(f["qty"]), float(f["price"]), float(f["fee"])
        sgn = 1.0 if f["side"] == "buy" else -1.0
        leg = f.get("leg") or "?"
        slip = 0.0 if leg == "tp" else qty * px * slippage_frac / (1.0 + slippage_frac)   # limit TP fills at limit
        p = book.setdefault(sym, _Open())
        if p.qty == 0 or (p.qty > 0) == (sgn > 0):          # open / add
            if p.trade is None:
                p.trade = {"symbol": sym, "side": "long" if sgn > 0 else "short", "entry_ts": f["ts"],
                           "decision_id": f.get("decision_id"), "qty": 0.0, "fees": 0.0, "slippage": 0.0,
                           "gross_pnl": 0.0, "net_pnl": 0.0, "exit_notional": 0.0, "exit_qty": 0.0}
            new_qty = p.qty + sgn * qty
            p.avg_px = (abs(p.qty) * p.avg_px + qty * px) / abs(new_qty)
            p.qty = new_qty
            p.fees_open += fee
            t = p.trade
            t["qty"] = max(t["qty"], abs(new_qty))
            t["entry_px"] = p.avg_px
            t["slippage"] += slip
            if t["decision_id"] is None:
                t["decision_id"] = f.get("decision_id")
            continue
        if p.trade is None:                                  # pragma: no cover - a reduce always follows an open
            continue
        closing = min(qty, abs(p.qty))
        gross = (px - p.avg_px) * closing * (1.0 if p.qty > 0 else -1.0)
        entry_fee_share = p.fees_open * closing / abs(p.qty)
        exit_fee_share = fee * closing / qty
        p.fees_open -= entry_fee_share
        p.qty += sgn * closing
        t = p.trade
        t["gross_pnl"] += gross
        t["fees"] += entry_fee_share + exit_fee_share
        t["net_pnl"] += gross - entry_fee_share - exit_fee_share
        t["slippage"] += slip * closing / qty
        t["exit_notional"] += px * closing
        t["exit_qty"] += closing
        t["exit_leg"] = leg
        if abs(p.qty) < 1e-12:
            t["exit_ts"] = f["ts"]
            t["exit_px"] = t["exit_notional"] / t["exit_qty"]
            out.append(t)
            book[sym] = _Open()
    return out


def trade_stats(trades: list[dict[str, Any]]) -> dict[str, Any]:
    wins = [t["net_pnl"] for t in trades if t["net_pnl"] > 0]
    losses = [t["net_pnl"] for t in trades if t["net_pnl"] <= 0]
    gross_win, gross_loss = sum(wins), -sum(losses)
    return {
        "trades": len(trades), "wins": len(wins), "losses": len(losses),
        "win_rate": _r(len(wins) / len(trades), 4) if trades else None,
        "profit_factor": _r(gross_win / gross_loss, 3) if gross_loss > 0 else None,   # null + wins > 0 = ∞
        "gross_win": _r(gross_win), "gross_loss": _r(gross_loss),
        "realized_pnl": _r(sum(t["net_pnl"] for t in trades)),
        "fees": _r(sum(t["fees"] for t in trades)), "slippage_est": _r(sum(t["slippage"] for t in trades)),
    }


def downsample(points: list[list[float]], n: int = EQUITY_POINTS_MAX) -> list[list[float]]:
    if len(points) <= n:
        return points
    step = (len(points) - 1) / (n - 1)
    return [points[round(i * step)] for i in range(n)]


def drawdown_tier(dd: float, cfg: DashboardConfig) -> str:
    if dd >= cfg.dd_halt:
        return "halt"
    if dd >= cfg.dd_reduce_only:
        return "reduce_only"
    if dd >= cfg.dd_step_down:
        return "step_down"
    return "none"


# ----------------------------------------------------------------------------- the snapshot
class DashboardReader:
    def __init__(self, cfg: DashboardConfig, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.cfg = cfg
        self.clock = clock

    def health(self) -> dict[str, Any]:
        return {"ok": True, "ts": _iso(self.clock()), "execution_mode": self.cfg.execution_mode,
                "journal_present": self.cfg.journal_path.is_file(),
                "kill_switch_present": self.cfg.kill_switch_path.exists()}

    def snapshot(self) -> dict[str, Any]:
        now = self.clock()
        errors: list[str] = []
        out: dict[str, Any] = {"ts": _iso(now), "execution_mode": self.cfg.execution_mode,
                               "cost_profile": self.cfg.cost_profile, "limits": self._limits()}
        out["kill_switch"] = self._kill_switch()
        out["recorder"] = self._section(errors, "recorder", lambda: self._recorder(now), None)
        db = None
        try:
            db = connect_ro(self.cfg.journal_path)
        except sqlite3.Error as exc:
            errors.append(f"journal: {exc}")
        try:
            out.update(self._from_journal(db, now, errors))
        finally:
            if db is not None:
                db.close()
        out["attention"] = self._attention(out)
        out["errors"] = errors
        return out

    # ------------------------------------------------------------------ sections
    @staticmethod
    def _section(errors: list[str], name: str, fn: Callable[[], Any], default: Any) -> Any:
        try:
            return fn()
        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(f"{name}: {type(exc).__name__}: {exc}"[:200])
            return default

    def _limits(self) -> dict[str, float]:
        c = self.cfg
        return {"daily_loss": c.daily_loss_limit, "caution_daily_loss": c.caution_daily_loss,
                "dd_step_down": c.dd_step_down, "dd_reduce_only": c.dd_reduce_only, "dd_halt": c.dd_halt}

    def _kill_switch(self) -> dict[str, Any]:
        p = self.cfg.kill_switch_path
        present = p.exists()
        reason = None
        if present:
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as fh:
                    reason = fh.read(200).strip() or None
            except OSError:
                reason = None
        return {"tripped": present, "reason": reason}

    def _recorder(self, now: datetime) -> dict[str, Any] | None:
        r = read_json_file(self.cfg.recorder_status_path)
        if r is None:
            return None
        ts = _parse_ts(r.get("ts"))
        age = (now - ts).total_seconds() if ts else None
        return {"ts": r.get("ts"), "age_s": _r(age, 0), "healthy": bool(r.get("healthy")),
                "stale": age is None or age > RECORDER_STALE_S, "events_total": r.get("events_total"),
                "gaps": r.get("gaps"), "reconnects": r.get("reconnects"), "disk_free_gb": r.get("disk_free_gb")}

    def _from_journal(self, db: sqlite3.Connection | None, now: datetime, errors: list[str]) -> dict[str, Any]:
        sec = self._section
        if db is None:
            state, trades_all = None, []
        else:
            state = sec(errors, "trader_state", lambda: self._state(db), None)
            trades_all = sec(errors, "trades", lambda: self._trades(db), [])
        acct = self._account(state, trades_all, now)
        out: dict[str, Any] = {"journal_present": db is not None, "account": acct,
                               "stats": trade_stats(trades_all),
                               "equity_curve": self._equity_curve(trades_all, acct, now)}
        if db is None:
            out.update({"mode": None, "regime": None, "trader_heartbeat": None, "brier": None,
                        "reflex": None, "escalations": [], "trades": [], "positions": []})
            return out
        out["mode"] = sec(errors, "mode", lambda: self._mode(db), None)
        out["regime"] = sec(errors, "regime", lambda: self._regime(db), None)
        out["trader_heartbeat"] = sec(errors, "heartbeat", lambda: self._trader_heartbeat(db, state, now), None)
        out["brier"] = sec(errors, "brier", lambda: self._brier(db, now), None)
        out["reflex"] = sec(errors, "reflex", lambda: self._reflex(db, now), None)
        out["escalations"] = sec(errors, "escalations", lambda: self._escalations(db, now), [])
        out["trades"] = sec(errors, "trade_details", lambda: self._trade_rows(db, trades_all), [])
        out["positions"] = self._positions(state)
        return out

    @staticmethod
    def _state(db: sqlite3.Connection) -> dict[str, Any] | None:
        row = db.execute("SELECT ts, json FROM trader_state WHERE id = 1").fetchone()
        if row is None:
            return None
        data = json.loads(row[1])
        data["_row_ts"] = row[0]
        return data

    @staticmethod
    def _account_epoch(db: sqlite3.Connection) -> str | None:
        """Fills before the last operator ``--reset-state`` belong to a previous paper account."""
        try:
            row = db.execute("SELECT MAX(reset_ts) FROM trader_state_archive").fetchone()
        except sqlite3.OperationalError:
            return None
        return row[0] if row else None

    def _trades(self, db: sqlite3.Connection) -> list[dict[str, Any]]:
        epoch = self._account_epoch(db)
        cur = db.execute(
            "SELECT f.json, o.leg, o.decision_id FROM fills f LEFT JOIN orders o "
            "ON o.client_order_id = f.client_order_id WHERE f.ts > ? ORDER BY f.ts, f.rowid", (epoch or "",))

        def fills() -> Iterator[dict[str, Any]]:                # streamed: memory does not grow with history
            for raw, leg, decision_id in cur:
                f = json.loads(raw)
                f["leg"], f["decision_id"] = leg, decision_id
                yield f
        return rebuild_trades(fills(), self.cfg.slippage_frac)

    def _account(self, state: dict[str, Any] | None, trades: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
        c = self.cfg
        start = c.starting_equity
        if state is None:
            equity = start + sum(t["net_pnl"] for t in trades)
            hwm, day_start, tier, day, halted_until, saved = max(equity, start), equity, "none", None, None, None
        else:
            pf = state["portfolio"]
            marks = pf.get("marks", {})
            equity = float(pf["cash"])
            for sym, p in pf.get("positions", {}).items():
                q, mark = float(p["qty"]), float(marks.get(sym, p["avg_px"]))
                equity += q * mark - abs(q) * mark * c.exit_cost_frac
            hwm = max(float(state["drawdown"]["hwm"]), equity)
            tier = state["drawdown"]["tier"]
            daily = state.get("daily", {})
            day, halted_until = daily.get("day"), daily.get("halted_until")
            day_start = float(daily["day_start_equity"]) if daily.get("day_start_equity") else equity
            saved = state.get("saved_ts")
        day_dt = _parse_ts(day)
        day_stale = day_dt is not None and day_dt.date() != now.astimezone(UTC).date()
        dd = max(0.0, (hwm - equity) / hwm) if hwm > 0 else 0.0
        daily_pnl = equity - day_start
        return {
            "starting_equity": _r(start), "equity": _r(equity), "hwm": _r(hwm),
            "total_pnl": _r(equity - start), "total_pnl_pct": _r((equity - start) / start, 5),
            "daily_pnl": _r(daily_pnl), "daily_pnl_pct": _r(daily_pnl / day_start, 5) if day_start else None,
            "daily_loss_frac": _r(max(0.0, -daily_pnl / day_start), 5) if day_start else 0.0,
            "day_start_equity": _r(day_start), "day": day, "day_stale": day_stale,
            "daily_halted_until": halted_until,
            "drawdown": _r(dd, 5), "drawdown_tier": tier, "drawdown_tier_computed": drawdown_tier(dd, c),
            "state_saved_ts": saved,
        }

    def _equity_curve(self, trades: list[dict[str, Any]], acct: dict[str, Any], now: datetime) -> list[list[float]]:
        """Realized equity after each closed trade, then the current (liquidation) equity. [epoch_s, equity]."""
        eq = self.cfg.starting_equity
        pts: list[list[float]] = []
        if trades:
            first = _parse_ts(trades[0]["entry_ts"])
            if first:
                pts.append([int(first.timestamp()), round(eq, 2)])
        for t in trades:
            eq += t["net_pnl"]
            ts = _parse_ts(t["exit_ts"])
            if ts:
                pts.append([int(ts.timestamp()), round(eq, 2)])
        pts = downsample(pts, EQUITY_POINTS_MAX - 1)
        pts.append([int(now.timestamp()), acct["equity"]])
        return pts

    @staticmethod
    def _mode(db: sqlite3.Connection) -> dict[str, Any] | None:
        row = db.execute("SELECT ts, to_mode, reason FROM mode_transitions ORDER BY id DESC LIMIT 1").fetchone()
        return {"mode": row[1], "since": row[0], "reason": row[2][:200]} if row else None

    @staticmethod
    def _regime(db: sqlite3.Connection) -> dict[str, Any] | None:
        row = db.execute("SELECT regime, as_of_ts, source, symbol FROM decisions "
                         "ORDER BY as_of_ts DESC LIMIT 1").fetchone()
        return {"regime": row[0], "as_of": row[1], "source": row[2], "symbol": row[3]} if row else None

    @staticmethod
    def _trader_heartbeat(db: sqlite3.Connection, state: dict[str, Any] | None, now: datetime) -> dict[str, Any]:
        cands = [state.get("_row_ts")] if state else []
        for sql in ("SELECT MAX(ts) FROM mode_transitions", "SELECT MAX(as_of_ts) FROM wake_decisions",
                    "SELECT MAX(as_of_ts) FROM decisions", "SELECT MAX(ts_bucket) FROM metrics"):
            try:
                cands.append(db.execute(sql).fetchone()[0])
            except sqlite3.OperationalError:
                continue
        tss = [t for t in (_parse_ts(c) for c in cands) if t is not None]
        if not tss:
            return {"ts": None, "age_s": None, "stale": True}
        last = max(tss)
        age = (now - last).total_seconds()
        return {"ts": _iso(last), "age_s": _r(age, 0), "stale": age > TRADER_STALE_S}

    @staticmethod
    def _brier(db: sqlite3.Connection, now: datetime) -> dict[str, Any]:
        row = db.execute("SELECT COUNT(*), AVG((p_dir - label) * (p_dir - label)), MAX(as_of_ts) FROM outcomes "
                         "WHERE origin = ? AND as_of_ts >= ?", (JEV_ORIGIN, _iso(now - BRIER_LOOKBACK))).fetchone()
        return {"n": row[0], "score": _r(row[1], 4), "last_as_of": row[2], "window_days": BRIER_LOOKBACK.days}

    @staticmethod
    def _reflex(db: sqlite3.Connection, now: datetime) -> dict[str, Any]:
        since = _iso(now - TELEMETRY_WINDOW)
        d = db.execute(
            "SELECT COUNT(*), "
            "SUM(source = 'jev'), SUM(source = 'fallback'), "
            "AVG(CASE WHEN source = 'jev' THEN direction_disagreement END), "
            "SUM(CASE WHEN source = 'jev' AND direction_disagreement > 0 THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN source = 'jev' AND abstain_reason IS NOT NULL THEN 1 ELSE 0 END) "
            "FROM decisions WHERE as_of_ts >= ?", (since,)).fetchone()
        w = db.execute("SELECT COUNT(*), SUM(wake) FROM wake_decisions WHERE as_of_ts >= ?", (since,)).fetchone()
        n, jev, fb, mean_dis, any_dis, abst = d[0], d[1] or 0, d[2] or 0, d[3], d[4] or 0, d[5] or 0
        return {
            "window_h": int(TELEMETRY_WINDOW.total_seconds() // 3600),
            "decisions": n, "jev_decisions": jev, "fallbacks": fb,
            "fallback_rate": _r(fb / n, 4) if n else None,
            "disagreement_mean": _r(mean_dis, 4),                      # mean pairwise argmax disagreement (K calls)
            "disagreement_rate": _r(any_dis / jev, 4) if jev else None,  # share of ensembles with any disagreement
            "instability_veto_rate": _r(abst / jev, 4) if jev else None,
            "wake_checks": w[0], "wake_pass_rate": _r((w[1] or 0) / w[0], 4) if w[0] else None,
        }

    @staticmethod
    def _escalations(db: sqlite3.Connection, now: datetime) -> list[dict[str, Any]]:
        rows = db.execute("SELECT kind, severity, count, last_ts, json FROM escalations WHERE last_ts >= ? "
                          "ORDER BY last_ts DESC LIMIT ?", (_iso(now - TELEMETRY_WINDOW), ESCALATIONS_LIMIT)).fetchall()
        out = []
        for kind, sev, count, last, raw in rows:
            try:
                detail = str(json.loads(raw).get("detail") or "")[:160]
            except (ValueError, AttributeError):
                detail = ""
            out.append({"kind": kind, "severity": sev, "count": count, "last_ts": last, "detail": detail})
        return out

    @staticmethod
    def _trade_rows(db: sqlite3.Connection, trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
        recent = trades[-TRADES_LIMIT:][::-1]
        ids = sorted({t["decision_id"] for t in recent if t.get("decision_id")})
        brackets: dict[str, dict[str, float | None]] = {}
        judged: dict[str, tuple[Any, Any]] = {}
        if ids:
            marks = ",".join("?" * len(ids))
            for did, leg, raw in db.execute(f"SELECT decision_id, leg, json FROM orders WHERE decision_id IN ({marks}) "
                                            "AND leg IN ('stop', 'tp')", ids):
                o = json.loads(raw)
                b = brackets.setdefault(did, {"sl": None, "tp": None})
                if leg == "stop":
                    b["sl"] = o.get("trigger_px")
                else:
                    b["tp"] = o.get("limit_px")
            for did, sq, conf in db.execute(
                    f"SELECT decision_id, json_extract(json, '$.setup_quality'), confidence FROM decisions "
                    f"WHERE decision_id IN ({marks})", ids):
                judged[did] = (sq, conf)
        rows = []
        for t in recent:
            did = t.get("decision_id")
            b = brackets.get(did, {}) if did else {}
            sq, conf = judged.get(did, (None, None)) if did else (None, None)
            sl = b.get("sl")
            risk = abs(t["entry_px"] - sl) * t["qty"] if sl else 0.0
            rows.append({
                "entry_ts": t["entry_ts"], "exit_ts": t["exit_ts"], "symbol": t["symbol"], "side": t["side"],
                "qty": _r(t["qty"], 8), "entry_px": _r(t["entry_px"], 4), "exit_px": _r(t["exit_px"], 4),
                "sl": _r(sl, 4), "tp": _r(b.get("tp"), 4), "exit_leg": t.get("exit_leg"),
                "fees": _r(t["fees"], 4), "slippage_est": _r(t["slippage"], 4),
                "gross_pnl": _r(t["gross_pnl"], 4), "net_pnl": _r(t["net_pnl"], 4),
                "r_multiple": _r(t["net_pnl"] / risk, 3) if risk > 0 else None,
                "setup_quality": sq, "confidence": _r(conf, 3),
            })
        return rows

    def _positions(self, state: dict[str, Any] | None) -> list[dict[str, Any]]:
        if not state:
            return []
        pf = state.get("portfolio", {})
        marks = pf.get("marks", {})
        resting = state.get("exchange", {}).get("resting", [])
        out = []
        for sym, p in sorted(pf.get("positions", {}).items()):
            q, avg = float(p["qty"]), float(p["avg_px"])
            mark = float(marks.get(sym, avg))
            sl = next((o.get("trigger_px") for o in resting if o.get("symbol") == sym and o.get("leg") == "stop"), None)
            tp = next((o.get("limit_px") for o in resting if o.get("symbol") == sym and o.get("leg") == "tp"), None)
            out.append({"symbol": sym, "side": "long" if q > 0 else "short", "qty": _r(abs(q), 8),
                        "entry_px": _r(avg, 4), "mark": _r(mark, 4), "sl": _r(sl, 4), "tp": _r(tp, 4),
                        "upnl": _r((mark - avg) * q, 4), "opened_ts": p.get("opened_ts"), "protected": sl is not None})
        return out

    def _attention(self, s: dict[str, Any]) -> list[dict[str, str]]:
        c, a = self.cfg, s["account"]
        out: list[dict[str, str]] = []

        def add(level: str, msg: str) -> None:
            out.append({"level": level, "msg": msg})

        if s["kill_switch"]["tripped"]:
            add("critical", "Kill switch is ARMED (file present): trading halted")
        dd = a["drawdown"] or 0.0
        if dd >= c.dd_halt:
            add("critical", f"Drawdown {dd:.2%} ≥ {c.dd_halt:.0%}: hard halt")
        elif dd >= c.dd_reduce_only:
            add("danger", f"Drawdown {dd:.2%} ≥ {c.dd_reduce_only:.0%}: reduce-only")
        elif dd >= c.dd_step_down:
            add("warn", f"Drawdown {dd:.2%} ≥ {c.dd_step_down:.0%}: size halved")
        loss = a["daily_loss_frac"] or 0.0
        if loss >= c.daily_loss_limit:
            add("danger", f"Daily loss {loss:.2%} ≥ {c.daily_loss_limit:.0%} limit: paused until 00:00 UTC")
        elif loss >= c.caution_daily_loss:
            add("warn", f"Daily loss {loss:.2%} ≥ {c.caution_daily_loss:.0%}: new entries blocked")
        m = s.get("mode")
        if m and m["mode"] in _ATTENTION_MODES:
            add("warn", f"Trader mode {m['mode']}: {m['reason']}")
        if not s.get("journal_present"):
            add("info", "No journal yet: trader has not started here")
        hb = s.get("trader_heartbeat")
        if s.get("journal_present") and (hb is None or hb["stale"]):
            add("warn", "Trader heartbeat stale")
        r = s.get("recorder")
        if r is None:
            add("warn", "No recorder status file")
        elif r["stale"] or not r["healthy"]:
            add("warn", "Recorder unhealthy or stale")
        naked = [p["symbol"] for p in s.get("positions", []) if not p["protected"]]
        if naked:
            add("critical", "Position(s) without a resting stop: " + ", ".join(naked))
        return out


class CachedReader:
    """Coalesces polls (several tabs, refresh clicks) into at most one journal read per ``ttl_s``."""

    def __init__(self, reader: DashboardReader, ttl_s: float = 2.0) -> None:
        import threading

        self.reader = reader
        self.ttl_s = ttl_s
        self._lock = threading.Lock()
        self._at = -1e18
        self._val: dict[str, Any] | None = None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            t = time.monotonic()
            if self._val is None or t - self._at >= self.ttl_s:
                self._val, self._at = self.reader.snapshot(), t
            return self._val
