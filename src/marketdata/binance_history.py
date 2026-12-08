"""Historical candles/aggTrades from data.binance.vision with CHECKSUM verification (02 ADR-0001).

Offline research input only (candle history for warm-up, edge evaluation and the W0 structure grid); never on the
hot path. Stdlib only: the recorder boundary test bans numpy and src.state from src/marketdata/, so klines are
returned as ``Kline`` records and converted to ``Bar`` in src/backtest/kline_bars.py.

Kline CSV format (verified 2026-12-06, specs/05_w0_structure_grid.md §1): no header, 12 columns; open_time and
close_time are MILLISECONDS through 2024 and MICROSECONDS from 2025.
"""

from __future__ import annotations

import csv
import hashlib
import io
import math
import os
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, Sequence

from src.common.errors import DataIntegrityError
from src.common.tls import install_system_trust

BASE = "https://data.binance.vision/data"


def daily_url(market: Literal["spot", "um"], dataset: Literal["klines", "aggTrades"], symbol: str, day: date,
              interval: str | None = None) -> str:
    prefix = f"{BASE}/spot/daily" if market == "spot" else f"{BASE}/futures/um/daily"
    if dataset == "klines":
        if not interval:
            raise ValueError("klines need an interval, e.g. '1m'")
        return f"{prefix}/klines/{symbol}/{interval}/{symbol}-{interval}-{day:%Y-%m-%d}.zip"
    return f"{prefix}/aggTrades/{symbol}/{symbol}-aggTrades-{day:%Y-%m-%d}.zip"


def download_daily(market: Literal["spot", "um"], dataset: Literal["klines", "aggTrades"], symbol: str,
                   day: date, dest: Path, *, interval: str | None = None) -> Path:
    import httpx

    install_system_trust()
    url = daily_url(market, dataset, symbol, day, interval)
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / url.rsplit("/", 1)[1]
    with httpx.Client(timeout=60.0, verify=True, follow_redirects=True) as client:
        checksum = client.get(url + ".CHECKSUM")
        checksum.raise_for_status()
        expected = checksum.text.split()[0].strip().lower()
        body = client.get(url)
        body.raise_for_status()
    if hashlib.sha256(body.content).hexdigest() != expected:
        raise DataIntegrityError(f"CHECKSUM mismatch for {url}")
    out.write_bytes(body.content)
    return out


# ----------------------------------------------------------------------------- monthly klines (W0)
_US_FLOOR = 10**14          # ≥ this → microseconds (2025+ files)
_MS_FLOOR = 10**11          # ≥ this → milliseconds (≤ 2024 files)
_UTC = timezone.utc


@dataclass(frozen=True)
class Kline:
    open_ts: datetime
    close_ts: datetime              # exclusive end: [open_ts, close_ts)
    open: float
    high: float
    low: float
    close: float
    volume: float
    taker_buy_volume: float
    trade_count: int


def monthly_url(market: Literal["spot", "um"], symbol: str, interval: str, year: int, month: int) -> str:
    prefix = f"{BASE}/spot/monthly" if market == "spot" else f"{BASE}/futures/um/monthly"
    return f"{prefix}/klines/{symbol}/{interval}/{symbol}-{interval}-{year:04d}-{month:02d}.zip"


def _sidecar(path: Path) -> Path:
    return path.with_name(path.name + ".CHECKSUM")


def cached_monthly_valid(path: Path) -> bool:
    """True iff the file and its CHECKSUM sidecar exist and the file's sha256 matches the sidecar."""
    path = Path(path)
    side = _sidecar(path)
    if not path.is_file() or not side.is_file():
        return False
    expected = side.read_text(encoding="ascii").split()[0].strip().lower()
    return hashlib.sha256(path.read_bytes()).hexdigest() == expected


def _atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def download_monthly(market: Literal["spot", "um"], symbol: str, interval: str, year: int, month: int,
                     dest: Path) -> Path:
    """Fetch one monthly kline zip, verify its published sha256, and cache it with a CHECKSUM sidecar.

    A cached file whose sidecar matches is returned without any network call. A mismatch writes nothing.
    """
    import httpx

    url = monthly_url(market, symbol, interval, year, month)
    dest = Path(dest)
    out = dest / url.rsplit("/", 1)[1]
    if cached_monthly_valid(out):
        return out
    install_system_trust()
    with httpx.Client(timeout=120.0, verify=True, follow_redirects=True) as client:
        checksum = client.get(url + ".CHECKSUM")
        checksum.raise_for_status()
        expected = checksum.text.split()[0].strip().lower()
        body = client.get(url)
        body.raise_for_status()
    if hashlib.sha256(body.content).hexdigest() != expected:
        raise DataIntegrityError(f"CHECKSUM mismatch for {url}")
    dest.mkdir(parents=True, exist_ok=True)
    _atomic_write(out, body.content)
    _atomic_write(_sidecar(out), f"{expected}  {out.name}\n".encode("ascii"))
    return out


def _to_us(raw: str, *, inclusive_end: bool = False) -> int:
    """Normalise to µs. ``inclusive_end`` turns Binance's inclusive close_time (…999 in its own unit) into the
    exclusive end, adding 1 BEFORE scaling so ms and µs files agree."""
    v = int(raw) + (1 if inclusive_end else 0)
    if v >= _US_FLOOR:
        return v
    if v >= _MS_FLOOR:
        return v * 1000
    raise DataIntegrityError(f"unrecognised kline timestamp unit: {raw}")


def _finite(raw: str) -> float:
    v = float(raw)
    if not math.isfinite(v):
        raise DataIntegrityError(f"non-finite kline value: {raw}")
    return v


def parse_klines(path: Path, interval_s: int) -> list[Kline]:
    """Parse one Binance kline zip. Strictly increasing, interval-aligned rows; gaps allowed (see find_gaps)."""
    return _parse_klines(path, interval_s, lenient=False)[0]


def parse_klines_lenient(path: Path, interval_s: int) -> tuple[list[Kline], int]:
    """Like parse_klines, but DROPS rows whose interval is truncated, off-grid or backwards, and counts them.

    Older Binance files (verified 2018-2023, 2026-12-07) contain truncated bars at exchange outages and a stretch of
    off-grid bars in Feb 2018. Dropped rows become gaps (find_gaps) so every window touching them is excluded. Rows
    are never shifted or patched. Bad prices, duplicates and unreadable rows still raise.
    """
    return _parse_klines(path, interval_s, lenient=True)


def _parse_klines(path: Path, interval_s: int, *, lenient: bool) -> tuple[list[Kline], int]:
    dropped = 0
    step_us = interval_s * 1_000_000
    try:
        with zipfile.ZipFile(Path(path)) as z:
            names = z.namelist()
            if len(names) != 1:
                raise DataIntegrityError(f"{path}: expected one CSV member, found {len(names)}")
            text = z.read(names[0]).decode("ascii")
    except (zipfile.BadZipFile, UnicodeDecodeError) as exc:
        raise DataIntegrityError(f"{path}: unreadable kline archive ({type(exc).__name__})") from exc
    out: list[Kline] = []
    prev_open: int | None = None
    epoch = datetime(1970, 1, 1, tzinfo=_UTC)
    for lineno, row in enumerate(csv.reader(io.StringIO(text)), start=1):
        if not row:
            continue
        if len(row) != 12:
            raise DataIntegrityError(f"{path}:{lineno}: expected 12 columns, got {len(row)}")
        try:
            open_us, end_us = _to_us(row[0]), _to_us(row[6], inclusive_end=True)
            o, h, lo, c = (_finite(x) for x in row[1:5])
            vol, taker = _finite(row[5]), _finite(row[9])
            trades = int(row[8])
        except ValueError as exc:
            raise DataIntegrityError(f"{path}:{lineno}: unparsable row") from exc
        if end_us - open_us != step_us or open_us % step_us:
            if lenient:
                dropped += 1
                continue
            raise DataIntegrityError(f"{path}:{lineno}: interval is not {interval_s}s or not aligned")
        if prev_open is not None and open_us <= prev_open:
            raise DataIntegrityError(f"{path}:{lineno}: open_time not strictly increasing")
        if min(o, h, lo, c) <= 0 or h < max(o, c) or lo > min(o, c) or vol < 0 or taker < 0 or trades < 0:
            raise DataIntegrityError(f"{path}:{lineno}: inconsistent OHLCV")
        open_ts = epoch + timedelta(microseconds=open_us)
        out.append(Kline(open_ts, open_ts + timedelta(seconds=interval_s), o, h, lo, c, vol, taker, trades))
        prev_open = open_us
    return out, dropped


def find_gaps(klines: Sequence[Kline], interval_s: int) -> list[tuple[datetime, datetime]]:
    """Missing stretches as (end of last present bar, open of next present bar)."""
    step = timedelta(seconds=interval_s)
    return [(a.close_ts, b.open_ts) for a, b in zip(klines, klines[1:]) if b.open_ts - a.open_ts != step]
