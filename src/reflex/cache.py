"""Per-sample Jev response cache keyed by (snapshot_id, question_set_version, model_id, sample_idx).

Jev is not reproducible, so this cache is what makes audits and backtests reproducible (spec 01 §3).
``ResponseCache(None)`` is in-memory; a path makes it a durable SQLite file.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from src.reflex.ensemble import JevSample

SampleKey = tuple[str, str, str, int]


class ResponseCache:
    def __init__(self, path: Path | None) -> None:
        self.path = Path(path) if path else None
        self._mem: dict[SampleKey, tuple[JevSample, str]] = {}
        self._db: sqlite3.Connection | None = None
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS samples (snapshot_id TEXT, qset TEXT, model_id TEXT, idx INTEGER, "
                "sample_json TEXT NOT NULL, raw_json TEXT NOT NULL, PRIMARY KEY (snapshot_id, qset, model_id, idx))")

    async def get(self, key: SampleKey) -> JevSample | None:
        hit = self._mem.get(key)
        if hit is not None:
            return hit[0]
        if self._db is not None:
            row = self._db.execute("SELECT sample_json, raw_json FROM samples WHERE snapshot_id=? AND qset=? AND "
                                   "model_id=? AND idx=?", key).fetchone()
            if row:
                sample = JevSample.from_json(row[0])
                self._mem[key] = (sample, row[1])
                return sample
        return None

    async def put(self, key: SampleKey, sample: JevSample, raw_json: str) -> None:
        self._mem[key] = (sample, raw_json)
        if self._db is not None:
            self._db.execute("INSERT OR REPLACE INTO samples VALUES (?,?,?,?,?,?)",
                             (*key, sample.to_json(), raw_json))

    def raw_json(self, key: SampleKey) -> str | None:
        hit = self._mem.get(key)
        return hit[1] if hit else None

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None
