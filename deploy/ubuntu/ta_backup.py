"""Daily online backup of the trader journal (WAL-mode SQLite), safe while the trader is writing.

    python deploy/ubuntu/ta_backup.py [--journal PATH] [--dest DIR] [--keep N]

Uses SQLite's online backup API (a consistent snapshot even under concurrent writes), verifies the copy with
PRAGMA integrity_check, then publishes it atomically as journal-YYYY-MM-DD.sqlite3 and prunes all but the newest
--keep copies. Stdlib only. Defaults come from TA_DATA_DIR / TA_BACKUP_DIR / TA_BACKUP_KEEP.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

PREFIX, SUFFIX = "journal-", ".sqlite3"


def backup(journal: Path, dest_dir: Path, *, day: str) -> Path:
    if not journal.is_file():
        raise FileNotFoundError(f"journal not found: {journal}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    final = dest_dir / f"{PREFIX}{day}{SUFFIX}"
    tmp = final.with_name(final.name + ".tmp")
    tmp.unlink(missing_ok=True)
    src = sqlite3.connect(f"{journal.resolve().as_uri()}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
            ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            dst.close()
    finally:
        src.close()
    if ok != "ok":
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"backup failed integrity_check: {ok}")
    os.replace(tmp, final)
    return final


def prune(dest_dir: Path, *, keep: int) -> list[Path]:
    """Delete all but the newest ``keep`` journal-YYYY-MM-DD backups. Touches nothing else in the directory."""
    if keep < 1:
        raise ValueError("keep must be >= 1")
    copies = sorted(p for p in dest_dir.glob(f"{PREFIX}????-??-??{SUFFIX}") if p.is_file())
    doomed = copies[:-keep]
    for p in doomed:
        p.unlink()
    return doomed


def main(argv: list[str] | None = None) -> int:
    data = Path(os.environ.get("TA_DATA_DIR", "/var/lib/tradingagents/data"))
    ap = argparse.ArgumentParser(prog="ta_backup.py", description=__doc__)
    ap.add_argument("--journal", type=Path, default=data / "journal.sqlite3")
    ap.add_argument("--dest", type=Path, default=Path(os.environ.get("TA_BACKUP_DIR",
                                                                     "/var/lib/tradingagents/backups")))
    ap.add_argument("--keep", type=int, default=int(os.environ.get("TA_BACKUP_KEEP", "14")))
    a = ap.parse_args(argv)
    try:
        out = backup(a.journal, a.dest, day=datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        removed = prune(a.dest, keep=a.keep)
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        print(f"backup FAILED: {exc}", file=sys.stderr)
        return 1
    print(f"backup ok: {out} ({out.stat().st_size} bytes); pruned {len(removed)} old copies")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
