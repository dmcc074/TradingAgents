"""Historical candles/aggTrades from data.binance.vision with CHECKSUM verification (02 ADR-0001).

Offline research input only (candle history for warm-up and edge evaluation); never on the hot path.
"""

from __future__ import annotations

import hashlib
from datetime import date
from pathlib import Path
from typing import Literal

from src.common.errors import DataIntegrityError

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

    from src.common.tls import install_system_trust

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
