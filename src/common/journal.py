"""Append-only audit journal: SQLite in WAL mode (02 §6.2).

Every write is an upsert, so restarts and replays are idempotent. Methods are synchronous
internally (single small writes); the async API exists so callers in the event loop share one style.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from uuid import UUID

from specs.schemas import (
    EscalationEvent,
    FillRecord,
    GateResult,
    ModeTransition,
    ReflexDecision,
    Severity,
    SnapshotEnvelope,
)

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1

_DDL = """
CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS envelopes (
    snapshot_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, as_of_ts TEXT NOT NULL, json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS wake_decisions (
    symbol TEXT NOT NULL, as_of_ts TEXT NOT NULL, wake INTEGER NOT NULL, triggers_json TEXT NOT NULL,
    PRIMARY KEY (symbol, as_of_ts));
CREATE TABLE IF NOT EXISTS jev_samples (
    snapshot_id TEXT NOT NULL, qset TEXT NOT NULL, model_id TEXT NOT NULL, sample_idx INTEGER NOT NULL,
    raw_json TEXT NOT NULL, latency_ms INTEGER NOT NULL, input_tokens INTEGER NOT NULL, ts TEXT NOT NULL,
    PRIMARY KEY (snapshot_id, qset, model_id, sample_idx));
CREATE TABLE IF NOT EXISTS decisions (
    decision_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, as_of_ts TEXT NOT NULL, source TEXT NOT NULL,
    direction TEXT NOT NULL, confidence REAL NOT NULL, regime TEXT NOT NULL,
    direction_disagreement REAL, direction_consensus REAL, abstain_reason TEXT, json TEXT NOT NULL,
    UNIQUE (symbol, as_of_ts));
CREATE TABLE IF NOT EXISTS gate_results (
    decision_id TEXT PRIMARY KEY, passed INTEGER NOT NULL, reason_code TEXT NOT NULL, json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS escalations (
    dedupe_key TEXT NOT NULL, hour_bucket TEXT NOT NULL, kind TEXT NOT NULL, severity TEXT NOT NULL,
    count INTEGER NOT NULL, first_ts TEXT NOT NULL, last_ts TEXT NOT NULL, json TEXT NOT NULL,
    PRIMARY KEY (dedupe_key, hour_bucket));
CREATE TABLE IF NOT EXISTS orders (
    client_order_id TEXT PRIMARY KEY, decision_id TEXT, leg TEXT NOT NULL, status TEXT NOT NULL, json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS fills (
    fill_id TEXT PRIMARY KEY, client_order_id TEXT NOT NULL, symbol TEXT NOT NULL, ts TEXT NOT NULL, json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ladder_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, tier_from TEXT NOT NULL, tier_to TEXT NOT NULL,
    equity REAL NOT NULL, hwm REAL NOT NULL, day_start_equity REAL);
CREATE TABLE IF NOT EXISTS mode_transitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, from_mode TEXT NOT NULL, to_mode TEXT NOT NULL,
    reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS metrics (
    name TEXT NOT NULL, labels TEXT NOT NULL, ts_bucket TEXT NOT NULL, count INTEGER NOT NULL, sum REAL NOT NULL,
    min REAL NOT NULL, max REAL NOT NULL, last REAL NOT NULL, PRIMARY KEY (name, labels, ts_bucket));
CREATE TABLE IF NOT EXISTS outcomes (
    decision_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, as_of_ts TEXT NOT NULL, side TEXT NOT NULL,
    p_dir REAL NOT NULL, regime TEXT NOT NULL, label INTEGER NOT NULL, r_multiple REAL NOT NULL,
    origin TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS trader_state (
    id INTEGER PRIMARY KEY CHECK (id = 1), ts TEXT NOT NULL, json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS trader_state_archive (
    id INTEGER PRIMARY KEY AUTOINCREMENT, saved_ts TEXT NOT NULL, reset_ts TEXT NOT NULL, json TEXT NOT NULL);
"""

JournalRecord = SnapshotEnvelope | ReflexDecision | GateResult | EscalationEvent | FillRecord | ModeTransition


def iso(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).isoformat()


class Journal:
    def __init__(self, path: Path, *, readonly: bool = False) -> None:
        """``readonly=True`` (review loop, reports): opened with SQLite ``mode=ro``: no DDL, no pragmas, and any
        write raises. It never creates a missing journal."""
        self.path = Path(path)
        self.readonly = readonly
        self._db: sqlite3.Connection | None = None

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self.start_sync()

    def start_sync(self) -> None:
        if self._db is not None:
            return
        if self.readonly:
            if not self.path.is_file():
                raise FileNotFoundError(f"journal not found: {self.path}")
            self._db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True,
                                       check_same_thread=False, isolation_level=None)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.executescript(_DDL)
        if db.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 0:
            db.execute("INSERT INTO schema_version(version) VALUES (?)", (SCHEMA_VERSION,))
        self._db = db

    async def close(self) -> None:
        self.close_sync()

    def close_sync(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None

    @property
    def db(self) -> sqlite3.Connection:
        if self._db is None:
            raise RuntimeError("journal not started")
        return self._db

    # ------------------------------------------------------------------ typed records
    async def append(self, record: JournalRecord) -> None:
        self.write(record)

    def write(self, record: JournalRecord) -> None:
        db = self.db
        if isinstance(record, SnapshotEnvelope):
            db.execute("INSERT OR REPLACE INTO envelopes VALUES (?,?,?,?)",
                       (record.snapshot_id, record.symbol, iso(record.as_of_ts), record.model_dump_json()))
        elif isinstance(record, ReflexDecision):
            raw = record.raw
            db.execute(
                "INSERT OR REPLACE INTO decisions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (str(record.decision_id), record.symbol, iso(record.as_of_ts), record.source, record.direction.value,
                 record.confidence, record.regime.value,
                 raw.direction_disagreement if raw else None, raw.direction_consensus if raw else None,
                 raw.abstain_reason.value if raw and raw.abstain_reason else None, record.model_dump_json()))
        elif isinstance(record, GateResult):
            db.execute("INSERT OR REPLACE INTO gate_results VALUES (?,?,?,?)",
                       (str(record.decision_id), int(record.passed), record.reason.value, record.model_dump_json()))
        elif isinstance(record, EscalationEvent):
            bucket = record.ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H")
            row = db.execute("SELECT count, first_ts FROM escalations WHERE dedupe_key=? AND hour_bucket=?",
                             (record.dedupe_key, bucket)).fetchone()
            count, first = (row[0] + 1, row[1]) if row else (1, iso(record.ts))
            db.execute("INSERT OR REPLACE INTO escalations VALUES (?,?,?,?,?,?,?,?)",
                       (record.dedupe_key, bucket, record.kind, record.severity.value, count, first, iso(record.ts),
                        record.model_dump_json()))
        elif isinstance(record, FillRecord):
            self._write_fill(record)
        elif isinstance(record, ModeTransition):
            db.execute("INSERT INTO mode_transitions(ts, from_mode, to_mode, reason) VALUES (?,?,?,?)",
                       (iso(record.ts), record.from_mode.value, record.to_mode.value, record.reason))
        else:  # pragma: no cover - guarded by the type union
            raise TypeError(f"unsupported journal record {type(record).__name__}")

    def _write_fill(self, record: FillRecord) -> None:
        """Insert-if-absent (specs/17 D1). Re-writing the same fill is a no-op; a DIFFERENT fill with an existing id
        keeps the original row and raises a CRITICAL reconciliation escalation instead of silently overwriting it."""
        raw = record.model_dump_json()
        row = self.db.execute("SELECT json FROM fills WHERE fill_id = ?", (record.fill_id,)).fetchone()
        if row is None:
            self.db.execute("INSERT INTO fills VALUES (?,?,?,?,?)",
                            (record.fill_id, record.client_order_id, record.symbol, iso(record.ts), raw))
            return
        if row[0] == raw:
            return
        detail = (f"fill id {record.fill_id} already journaled with different contents; original kept, "
                  f"new fill NOT recorded ({record.symbol} {record.side} {record.qty} @ {record.price})")
        log.critical("%s", detail)
        self.write(EscalationEvent(kind="reconciliation", severity=Severity.CRITICAL, symbol=record.symbol,
                                   decision_id=None, ts=record.ts, detail=detail,
                                   dedupe_key="reconciliation:fill_id_conflict"))

    # ------------------------------------------------------------------ other tables
    def record_wake(self, symbol: str, as_of_ts: datetime, wake: bool, triggers: Iterable[str]) -> None:
        self.db.execute("INSERT OR REPLACE INTO wake_decisions VALUES (?,?,?,?)",
                        (symbol, iso(as_of_ts), int(wake), json.dumps(list(triggers))))

    def record_jev_sample(self, snapshot_id: str, qset: str, model_id: str, idx: int, raw_json: str,
                          latency_ms: int, input_tokens: int, ts: datetime) -> None:
        self.db.execute("INSERT OR REPLACE INTO jev_samples VALUES (?,?,?,?,?,?,?,?)",
                        (snapshot_id, qset, model_id, idx, raw_json, latency_ms, input_tokens, iso(ts)))

    def record_order(self, client_order_id: str, decision_id: UUID | None, leg: str, status: str,
                     payload: dict[str, Any]) -> None:
        self.db.execute("INSERT OR REPLACE INTO orders VALUES (?,?,?,?,?)",
                        (client_order_id, str(decision_id) if decision_id else None, leg, status,
                         json.dumps(payload, sort_keys=True, default=str)))

    def record_ladder_event(self, ts: datetime, tier_from: str, tier_to: str, equity: float, hwm: float,
                            day_start_equity: float | None) -> None:
        self.db.execute("INSERT INTO ladder_events(ts, tier_from, tier_to, equity, hwm, day_start_equity) "
                        "VALUES (?,?,?,?,?,?)", (iso(ts), tier_from, tier_to, equity, hwm, day_start_equity))

    def record_outcome(self, *, decision_id: UUID, symbol: str, as_of_ts: datetime, side: str, p_dir: float,
                       regime: str, label: int, r_multiple: float, origin: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO outcomes VALUES (?,?,?,?,?,?,?,?,?)",
                        (str(decision_id), symbol, iso(as_of_ts), side, p_dir, regime, int(label), r_multiple, origin))

    def upsert_metric(self, name: str, labels: str, ts_bucket: str, count: int, total: float, lo: float, hi: float,
                      last: float) -> None:
        row = self.db.execute("SELECT count, sum, min, max FROM metrics WHERE name=? AND labels=? AND ts_bucket=?",
                              (name, labels, ts_bucket)).fetchone()
        if row:
            count, total, lo, hi = row[0] + count, row[1] + total, min(row[2], lo), max(row[3], hi)
        self.db.execute("INSERT OR REPLACE INTO metrics VALUES (?,?,?,?,?,?,?,?)",
                        (name, labels, ts_bucket, count, total, lo, hi, last))

    # ------------------------------------------------------------------ restart state (02 §7.1)
    def save_state(self, ts: datetime, data: dict[str, Any]) -> None:
        """Single-row, atomic upsert of the trader's restart state (ladder, paper account, brackets)."""
        self.db.execute("INSERT OR REPLACE INTO trader_state VALUES (1, ?, ?)",
                        (iso(ts), json.dumps(data, sort_keys=True)))

    def load_state_json(self) -> str | None:
        row = self.db.execute("SELECT json FROM trader_state WHERE id = 1").fetchone()
        return None if row is None else str(row[0])

    def load_state(self) -> dict[str, Any] | None:
        raw = self.load_state_json()
        return None if raw is None else json.loads(raw)

    def reset_state(self, ts: datetime) -> bool:
        """Operator reset: archive the saved state and clear it (the next start is a fresh account)."""
        row = self.db.execute("SELECT ts, json FROM trader_state WHERE id = 1").fetchone()
        if row is None:
            return False
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("INSERT INTO trader_state_archive(saved_ts, reset_ts, json) VALUES (?,?,?)",
                            (row[0], iso(ts), row[1]))
            self.db.execute("DELETE FROM trader_state WHERE id = 1")
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise
        return True

    def max_fill_seq(self, prefix: str) -> int:
        """Highest numeric suffix of fill ids with ``prefix`` (fill ids must never be reused: fills are upserted)."""
        n = 0
        for (fid,) in self.db.execute("SELECT fill_id FROM fills WHERE fill_id LIKE ?", (prefix + "%",)):
            tail = str(fid)[len(prefix):]
            if tail.isdigit():
                n = max(n, int(tail))
        return n

    # ------------------------------------------------------------------ queries
    async def has_decision(self, symbol: str, as_of_ts: datetime) -> bool:
        row = self.db.execute("SELECT 1 FROM decisions WHERE symbol=? AND as_of_ts=?",
                              (symbol, iso(as_of_ts))).fetchone()
        return row is not None

    def decisions_between(self, start: datetime, end: datetime) -> list[ReflexDecision]:
        rows = self.db.execute("SELECT json FROM decisions WHERE as_of_ts >= ? AND as_of_ts < ? ORDER BY as_of_ts, symbol",
                               (iso(start), iso(end))).fetchall()
        return [ReflexDecision.model_validate_json(r[0]) for r in rows]

    def rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        return list(self.db.execute(sql, params).fetchall())
