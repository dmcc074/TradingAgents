"""Daily session analysis from the journal: decisions, abstentions, fallbacks, gates, ensemble disagreement."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from src.common.journal import Journal, iso

UTC = timezone.utc


@dataclass(frozen=True)
class SessionReport:
    day: date
    snapshots: int
    wakes: int
    decisions_by_source: dict[str, int] = field(default_factory=dict)
    directions: dict[str, int] = field(default_factory=dict)
    abstentions: dict[str, int] = field(default_factory=dict)
    fallbacks: dict[str, int] = field(default_factory=dict)
    gate_reasons: dict[str, int] = field(default_factory=dict)
    mean_direction_disagreement: float | None = None
    mean_direction_consensus: float | None = None
    fills: int = 0
    fees: float = 0.0
    escalations: dict[str, int] = field(default_factory=dict)


def analyze_day(journal_path: Path, day: date) -> SessionReport:
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    a, b = iso(start), iso(start + timedelta(days=1))
    j = Journal(journal_path, readonly=True)
    j.start_sync()
    try:
        snaps = j.rows("SELECT COUNT(*) FROM envelopes WHERE as_of_ts >= ? AND as_of_ts < ?", (a, b))[0][0]
        wakes = j.rows("SELECT COALESCE(SUM(wake), 0) FROM wake_decisions WHERE as_of_ts >= ? AND as_of_ts < ?",
                       (a, b))[0][0]
        rows = j.rows("SELECT source, direction, abstain_reason, direction_disagreement, direction_consensus, json "
                      "FROM decisions WHERE as_of_ts >= ? AND as_of_ts < ?", (a, b))
        by_src, dirs, abst, fb = Counter(), Counter(), Counter(), Counter()
        dis, con = [], []
        for src, direction, abstain, d, c, js in rows:
            by_src[src] += 1
            dirs[direction] += 1
            if abstain:
                abst[abstain] += 1
            if src == "fallback":
                fb[json.loads(js).get("fallback_reason") or "unknown"] += 1
            if d is not None:
                dis.append(d)
            if c is not None:
                con.append(c)
        gates: Counter[str] = Counter(dict(j.rows(
            "SELECT g.reason_code, COUNT(*) FROM gate_results g JOIN decisions d ON d.decision_id = g.decision_id "
            "WHERE d.as_of_ts >= ? AND d.as_of_ts < ? GROUP BY g.reason_code", (a, b))))
        fills = j.rows("SELECT json FROM fills WHERE ts >= ? AND ts < ?", (a, b))
        fees = sum(json.loads(f[0])["fee"] for f in fills)
        esc = Counter({k: n for k, n in j.rows("SELECT kind, SUM(count) FROM escalations WHERE last_ts >= ? AND "
                                                "last_ts < ? GROUP BY kind", (a, b))})
    finally:
        j.close_sync()
    return SessionReport(day=day, snapshots=int(snaps), wakes=int(wakes), decisions_by_source=dict(by_src),
                         directions=dict(dirs), abstentions=dict(abst), fallbacks=dict(fb), gate_reasons=dict(gates),
                         mean_direction_disagreement=sum(dis) / len(dis) if dis else None,
                         mean_direction_consensus=sum(con) / len(con) if con else None,
                         fills=len(fills), fees=fees, escalations=dict(esc))
