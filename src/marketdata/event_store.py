"""Recorder event store (02 ADR-0005).

Layout: <root>/<source>/<symbol>/<YYYY-MM-DD>/<HH>-<open_ms>.jsonl, one JSON RawEvent per line.
When a file is sealed (UTC hour rolls over, or close()) it is gzipped to ``.jsonl.gz`` and a
``.jsonl.gz.sha256`` sidecar is written. Sealed files are immutable; readers verify the sidecar.
The ``-<open_ms>`` suffix keeps reopened hours (after a restart) from colliding.
"""

from __future__ import annotations

import gzip
import hashlib
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import IO, Iterator, Sequence

from pydantic import ValidationError

from specs.schemas import RawEvent
from src.common.clock import Clock
from src.common.errors import DataIntegrityError

UTC = timezone.utc


@dataclass
class _Open:
    hour: datetime
    path: Path
    fh: IO[str]


def _hour(ts: datetime) -> datetime:
    return ts.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def seal(path: Path) -> Path:
    """gzip ``path`` → ``path.gz`` + sha256 sidecar; remove the plain file. Returns the gz path."""
    gz_path = path.with_name(path.name + ".gz")
    tmp = gz_path.with_name(gz_path.name + ".tmp")
    with path.open("rb") as src, gzip.open(tmp, "wb", compresslevel=6) as dst:
        while chunk := src.read(1 << 20):
            dst.write(chunk)
    os.replace(tmp, gz_path)
    digest = hashlib.sha256(gz_path.read_bytes()).hexdigest()
    sidecar = gz_path.with_name(gz_path.name + ".sha256")
    sidecar.write_text(f"{digest}  {gz_path.name}\n", encoding="ascii")
    path.unlink()
    return gz_path


class EventWriter:
    def __init__(self, root: Path, clock: Clock) -> None:
        self.root = Path(root)
        self.clock = clock
        self._open: dict[tuple[str, str], _Open] = {}
        self._last_flush = clock.now()
        self.flush_every = timedelta(seconds=1)

    def _file_for(self, ev: RawEvent) -> IO[str]:
        key = (ev.source, ev.symbol)
        hour = _hour(ev.recv_ts)
        cur = self._open.get(key)
        if cur is not None and cur.hour != hour:
            cur.fh.close()
            seal(cur.path)
            cur = None
        if cur is None:
            d = self.root / ev.source / ev.symbol / hour.strftime("%Y-%m-%d")
            d.mkdir(parents=True, exist_ok=True)
            opened_ms = int(self.clock.now().timestamp() * 1000)
            path = d / f"{hour:%H}-{opened_ms}.jsonl"
            n = 0
            while path.exists() or path.with_name(path.name + ".gz").exists():
                n += 1
                path = d / f"{hour:%H}-{opened_ms}-{n}.jsonl"
            cur = _Open(hour, path, path.open("a", encoding="utf-8", newline="\n"))
            self._open[key] = cur
        return cur.fh

    def write(self, ev: RawEvent) -> None:
        fh = self._file_for(ev)
        fh.write(ev.model_dump_json())
        fh.write("\n")
        now = self.clock.now()
        if now - self._last_flush >= self.flush_every:
            self.flush()
            self._last_flush = now

    def flush(self) -> None:
        for cur in self._open.values():
            cur.fh.flush()

    def write_gap(self, source: str, symbol: str, channel: str, start: datetime, end: datetime) -> None:
        recv = max(end, self.clock.now())
        self.write(RawEvent(source=source, channel="gap", symbol=symbol, event_ts=end, recv_ts=recv, seq=0,  # type: ignore[arg-type]
                            payload={"channel": channel, "start": start.astimezone(UTC).isoformat(),
                                     "end": end.astimezone(UTC).isoformat()}))

    def close(self) -> None:
        for cur in self._open.values():
            cur.fh.close()
            seal(cur.path)
        self._open.clear()


def _verify(gz: Path) -> None:
    sidecar = gz.with_name(gz.name + ".sha256")
    if sidecar.exists():
        expected = sidecar.read_text(encoding="ascii").split()[0]
        if hashlib.sha256(gz.read_bytes()).hexdigest() != expected:
            raise DataIntegrityError(f"sha256 mismatch for {gz}")


def read_events(files: Sequence[Path]) -> Iterator[RawEvent]:
    """Yield events from .jsonl / .jsonl.gz files in the given order; sidecars are skipped."""
    for f in files:
        f = Path(f)
        if f.name.endswith(".sha256") or f.name.endswith(".tmp"):
            continue
        if f.name.endswith(".gz"):
            _verify(f)
            try:
                text = gzip.decompress(f.read_bytes()).decode("utf-8")
            except (OSError, EOFError, UnicodeDecodeError) as exc:
                raise DataIntegrityError(f"corrupt gzip {f}: {exc}") from exc
        else:
            text = f.read_text(encoding="utf-8")
        for n, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                yield RawEvent.model_validate_json(line)
            except ValidationError as exc:
                raise DataIntegrityError(f"{f}:{n}: invalid event") from exc


def list_event_files(root: Path, *, source: str | None = None, symbol: str | None = None) -> list[Path]:
    base = Path(root)
    if source:
        base = base / source
        if symbol:
            base = base / symbol
    return sorted(p for p in base.rglob("*.jsonl*") if not p.name.endswith((".sha256", ".tmp")))
