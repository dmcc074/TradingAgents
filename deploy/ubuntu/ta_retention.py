"""Optional pruning of SEALED recorder event files older than TA_EVENT_RETENTION_DAYS (off unless configured).

    python deploy/ubuntu/ta_retention.py [--events DIR] [--days N] [--dry-run]

The edge evaluation (Gate 4a) and replays need history, so this does nothing unless a retention period is set,
and it refuses periods under MIN_DAYS. Age comes from the UTC date directory in the event-store layout
(<events>/<source>/<symbol>/<YYYY-MM-DD>/), never from mtimes. Only sealed ``*.jsonl.gz`` files and their
``.sha256`` sidecars are deleted; an open ``.jsonl`` file and anything else are never touched. Stdlib only.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

MIN_DAYS = 30
_DAY_DIR = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def expired_files(events: Path, *, days: int, today: date) -> list[Path]:
    if days < MIN_DAYS:
        raise ValueError(f"retention must be >= {MIN_DAYS} days (got {days})")
    cutoff = today - timedelta(days=days)
    out: list[Path] = []
    for day_dir in sorted(events.glob("*/*/*")):          # <source>/<symbol>/<YYYY-MM-DD>
        if not (day_dir.is_dir() and _DAY_DIR.match(day_dir.name)):
            continue
        try:
            d = date.fromisoformat(day_dir.name)
        except ValueError:
            continue
        if d >= cutoff:
            continue
        for p in sorted(day_dir.iterdir()):
            if p.is_file() and (p.name.endswith(".jsonl.gz") or p.name.endswith(".jsonl.gz.sha256")):
                out.append(p)
    return out


def prune(events: Path, *, days: int, today: date, dry_run: bool = False) -> list[Path]:
    doomed = expired_files(events, days=days, today=today)
    if not dry_run:
        for p in doomed:
            p.unlink()
        for day_dir in {p.parent for p in doomed}:
            if not any(day_dir.iterdir()):
                day_dir.rmdir()
    return doomed


def main(argv: list[str] | None = None) -> int:
    data = Path(os.environ.get("TA_DATA_DIR", "/var/lib/tradingagents/data"))
    ap = argparse.ArgumentParser(prog="ta_retention.py", description=__doc__)
    ap.add_argument("--events", type=Path, default=data / "events")
    ap.add_argument("--days", type=int, default=None, help="default TA_EVENT_RETENTION_DAYS; unset = do nothing")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    raw = a.days if a.days is not None else os.environ.get("TA_EVENT_RETENTION_DAYS", "").strip()
    if raw in ("", None):
        print("retention: TA_EVENT_RETENTION_DAYS not set; nothing deleted")
        return 0
    try:
        doomed = prune(a.events, days=int(raw), today=datetime.now(timezone.utc).date(), dry_run=a.dry_run)
    except ValueError as exc:
        print(f"retention REFUSED: {exc}", file=sys.stderr)
        return 2
    verb = "would delete" if a.dry_run else "deleted"
    print(f"retention: {verb} {len(doomed)} files older than {raw} days under {a.events}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
