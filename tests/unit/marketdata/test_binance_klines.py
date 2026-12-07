"""Binance monthly klines: URL, checksum-verified download, parser (specs/05_w0_structure_grid.md §1-2, T1).

Verified 2026-12-06: no header row, 12 columns, open_time in MILLISECONDS through 2024 and MICROSECONDS from 2025.
No network: the HTTP client is monkeypatched.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.common.errors import DataIntegrityError
from tests.conftest import impl

UTC = timezone.utc
STEP_MS = 300_000


def _row(open_ms: int, o: float, h: float, lo: float, c: float, *, unit: str = "ms", interval_ms: int = STEP_MS) -> str:
    mult = 1000 if unit == "us" else 1
    close = (open_ms + interval_ms) * mult - 1
    return f"{open_ms * mult},{o:.8f},{h:.8f},{lo:.8f},{c:.8f},10.0,{close},1000.0,42,4.0,400.0,0"


def _zip(path: Path, rows: list[str], inner: str = "X.csv") -> Path:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(inner, "\n".join(rows) + "\n")
    path.write_bytes(buf.getvalue())
    return path


T_2024 = 1733011200000          # 2024-12-01T00:00:00Z (ms)
T_2025 = 1761955200000          # 2025-11-01T00:00:00Z (ms)


def test_monthly_url() -> None:
    bh = impl("src.marketdata.binance_history")
    assert bh.monthly_url("spot", "BTCUSDT", "5m", 2024, 12) == (
        "https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/5m/BTCUSDT-5m-2024-12.zip")


def test_parse_klines_ms_and_us(tmp_path: Path) -> None:
    bh = impl("src.marketdata.binance_history")
    ms = bh.parse_klines(_zip(tmp_path / "a.zip", [_row(T_2024, 1, 2, 0.5, 1.5)]), 300)
    us = bh.parse_klines(_zip(tmp_path / "b.zip", [_row(T_2025, 1, 2, 0.5, 1.5, unit="us")]), 300)
    assert ms[0].open_ts == datetime(2024, 12, 1, tzinfo=UTC)
    assert us[0].open_ts == datetime(2025, 11, 1, tzinfo=UTC)
    for k in (ms[0], us[0]):
        assert (k.close_ts - k.open_ts).total_seconds() == 300
        assert (k.open, k.high, k.low, k.close) == (1.0, 2.0, 0.5, 1.5)
        assert k.volume == 10.0 and k.taker_buy_volume == 4.0 and k.trade_count == 42


@pytest.mark.parametrize("rows", [
    [_row(T_2024 + STEP_MS, 1, 2, 0.5, 1.5), _row(T_2024, 1, 2, 0.5, 1.5)],            # non-monotonic
    [_row(T_2024, 1, 2, 0.5, 1.5), _row(T_2024, 1, 2, 0.5, 1.5)],                        # duplicate
    [_row(T_2024, 1, 2, 0.5, 1.5, interval_ms=60_000)],                                 # wrong interval
    [_row(T_2024, 1, 1.2, 0.5, 1.5)],                                                   # high < close
    [_row(T_2024, 1, 2, 1.2, 1.5)],                                                     # low > open
    ["1733011200000,1,2,0.5"],                                                          # column count
    [_row(T_2024, 1, 2, 0.5, 1.5).replace("1.50000000", "nan")],                        # non-finite
    ["12345,1,2,0.5,1.5,10,12345,1,1,1,1,0"],                                           # unknown time unit
])
def test_parse_rejects_bad_rows(tmp_path: Path, rows: list[str]) -> None:
    bh = impl("src.marketdata.binance_history")
    with pytest.raises(DataIntegrityError):
        bh.parse_klines(_zip(tmp_path / "bad.zip", rows), 300)


def test_parse_allows_and_reports_gaps(tmp_path: Path) -> None:
    bh = impl("src.marketdata.binance_history")
    rows = [_row(T_2024 + i * STEP_MS, 1, 2, 0.5, 1.5) for i in (0, 1, 4, 5)]
    ks = bh.parse_klines(_zip(tmp_path / "g.zip", rows), 300)
    assert len(ks) == 4
    gaps = bh.find_gaps(ks, 300)
    assert gaps == [(ks[1].close_ts, ks[2].open_ts)]


class _Resp:
    def __init__(self, content: bytes) -> None:
        self.content, self.text = content, content.decode("latin-1")

    def raise_for_status(self) -> None:
        return None


class _FakeClient:
    calls: list[str] = []
    files: dict[str, bytes] = {}

    def __init__(self, *a, **k) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a) -> None:
        return None

    def get(self, url: str) -> _Resp:
        _FakeClient.calls.append(url)
        return _Resp(_FakeClient.files[url])


def _serve(monkeypatch: pytest.MonkeyPatch, bh, body: bytes, checksum_hex: str) -> str:
    import httpx

    url = bh.monthly_url("spot", "BTCUSDT", "5m", 2024, 12)
    _FakeClient.calls, _FakeClient.files = [], {
        url: body, url + ".CHECKSUM": f"{checksum_hex}  BTCUSDT-5m-2024-12.zip\n".encode()}
    monkeypatch.setattr(httpx, "Client", _FakeClient)
    monkeypatch.setattr(bh, "install_system_trust", lambda: None, raising=False)
    return url


def test_download_monthly_checksum_mismatch_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bh = impl("src.marketdata.binance_history")
    body = _zip(tmp_path / "src.zip", [_row(T_2024, 1, 2, 0.5, 1.5)]).read_bytes()
    _serve(monkeypatch, bh, body, "0" * 64)
    dest = tmp_path / "cache"
    with pytest.raises(DataIntegrityError):
        bh.download_monthly("spot", "BTCUSDT", "5m", 2024, 12, dest)
    assert not dest.exists() or not any(dest.iterdir())


def test_download_monthly_caches_and_skips_refetch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bh = impl("src.marketdata.binance_history")
    body = _zip(tmp_path / "src.zip", [_row(T_2024, 1, 2, 0.5, 1.5)]).read_bytes()
    _serve(monkeypatch, bh, body, hashlib.sha256(body).hexdigest())
    dest = tmp_path / "cache"
    out = bh.download_monthly("spot", "BTCUSDT", "5m", 2024, 12, dest)
    assert out.read_bytes() == body and len(_FakeClient.calls) == 2
    again = bh.download_monthly("spot", "BTCUSDT", "5m", 2024, 12, dest)
    assert again == out and len(_FakeClient.calls) == 2          # cached + sidecar matches → no network
    assert bh.cached_monthly_valid(out)


def test_cached_file_tampered_is_invalid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bh = impl("src.marketdata.binance_history")
    body = _zip(tmp_path / "src.zip", [_row(T_2024, 1, 2, 0.5, 1.5)]).read_bytes()
    _serve(monkeypatch, bh, body, hashlib.sha256(body).hexdigest())
    out = bh.download_monthly("spot", "BTCUSDT", "5m", 2024, 12, tmp_path / "cache")
    out.write_bytes(body + b"x")
    assert not bh.cached_monthly_valid(out)


def test_lenient_parse_drops_and_counts_irregular_rows(tmp_path: Path) -> None:
    """Real 2018-2023 files carry truncated outage bars and a 243-row off-grid stretch (verified 2026-12-07).
    Lenient mode drops them (they become gaps), counts them, and never shifts or patches a bar."""
    bh = impl("src.marketdata.binance_history")
    good = [_row(T_2024 + i * STEP_MS, 1, 2, 0.5, 1.5) for i in range(4)]
    truncated = f"{T_2024 + 4 * STEP_MS},1,2,0.5,1.5,1.0,{T_2024 + 4 * STEP_MS + 14_838},1,1,0.5,0.5,0"
    off_grid = f"{T_2024 + 5 * STEP_MS + 123},1,2,0.5,1.5,1.0,{T_2024 + 6 * STEP_MS + 122},1,1,0.5,0.5,0"
    backwards = f"{T_2024 + 7 * STEP_MS},1,2,0.5,1.5,1.0,{T_2024 + 6 * STEP_MS},1,1,0.5,0.5,0"
    after = _row(T_2024 + 8 * STEP_MS, 1, 2, 0.5, 1.5)
    path = _zip(tmp_path / "irr.zip", good + [truncated, off_grid, backwards, after])
    with pytest.raises(DataIntegrityError):
        bh.parse_klines(path, 300)                                        # strict stays strict
    ks, dropped = bh.parse_klines_lenient(path, 300)
    assert dropped == 3 and len(ks) == 5
    assert [k.open_ts for k in ks][-1] == datetime(2024, 12, 1, 0, 40, tzinfo=UTC)
    assert bh.find_gaps(ks, 300) == [(ks[3].close_ts, ks[4].open_ts)]


def test_lenient_parse_still_rejects_bad_prices(tmp_path: Path) -> None:
    bh = impl("src.marketdata.binance_history")
    with pytest.raises(DataIntegrityError):
        bh.parse_klines_lenient(_zip(tmp_path / "p.zip", [_row(T_2024, 1, 1.2, 0.5, 1.5)]), 300)
