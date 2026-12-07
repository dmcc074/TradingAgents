"""W0 CLI (specs/06_w0_implementation_plan.md T7). No network: --offline with a synthetic, checksummed cache."""

from __future__ import annotations

import hashlib
import io
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

from tests.conftest import impl

UTC = timezone.utc


def _tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(root)).encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def _month_zip(dest: Path, pair: str, year: int, month: int, n: int, seed: int) -> None:
    rng = np.random.default_rng(seed)
    start = int(datetime(year, month, 1, tzinfo=UTC).timestamp()) * 1000
    c = 100.0 * np.exp(np.cumsum(rng.normal(0, 0.004, n)))
    o = np.concatenate([[100.0], c[:-1]])
    rows = []
    for i in range(n):
        t = start + i * 300_000
        hi, lo = max(o[i], c[i]) * 1.001, min(o[i], c[i]) * 0.999
        rows.append(f"{t},{o[i]:.8f},{hi:.8f},{lo:.8f},{c[i]:.8f},1.0,{t + 299_999},1.0,5,0.5,0.5,0")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("x.csv", "\n".join(rows) + "\n")
    name = f"{pair}-5m-{year:04d}-{month:02d}.zip"
    d = dest / "history" / "binance" / "spot" / "klines" / pair / "5m"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_bytes(buf.getvalue())
    (d / (name + ".CHECKSUM")).write_text(f"{hashlib.sha256(buf.getvalue()).hexdigest()}  {name}\n")


@pytest.fixture()
def data(tmp_path: Path) -> Path:
    d = tmp_path / "ta-data"
    for i, pair in enumerate(("BTCUSDT", "ETHUSDT")):
        for j, (y, m) in enumerate(((2025, 1), (2025, 2))):
            _month_zip(d, pair, y, m, 1500, seed=10 * i + j)
    return d


def _args(data: Path, reports: Path, *extra: str) -> list[str]:
    return ["--symbols", "BTC", "ETH", "--from", "2025-01", "--to", "2025-02", "--data", str(data),
            "--reports-dir", str(reports), "--offline", "--stops", "50,200", "--ratios", "2",
            "--horizons", "12,48", *extra]


def test_cli_offline_writes_report_and_never_touches_config(tmp_path: Path, data: Path,
                                                            capsys: pytest.CaptureFixture[str]) -> None:
    cli, cfg = impl("src.backtest.structure_cli"), impl("src.common.config")
    config_dir = cfg.project_root() / "config"
    before = _tree_digest(config_dir)
    reports = tmp_path / "reports"
    assert cli.main(_args(data, reports)) == 0
    md = sorted(reports.glob("w0_structure_grid_2025-01_2025-02_*.md"))
    csv = sorted(reports.glob("w0_structure_grid_2025-01_2025-02_*.csv"))
    assert len(md) == 1 and len(csv) == 1
    text = md[0].read_text(encoding="utf-8")
    assert "BTC,ETH" in text and "cells tested" in text
    assert _tree_digest(config_dir) == before


def test_rerun_identical_is_noop_and_divergent_content_fails(tmp_path: Path, data: Path) -> None:
    cli = impl("src.backtest.structure_cli")
    reports = tmp_path / "reports"
    assert cli.main(_args(data, reports)) == 0
    files = sorted(reports.iterdir())
    snap = {p.name: p.read_bytes() for p in files}
    assert cli.main(_args(data, reports)) == 0                     # identical → no-op
    assert {p.name: p.read_bytes() for p in sorted(reports.iterdir())} == snap
    md = next(p for p in files if p.suffix == ".md")
    md.write_text("tampered\n", encoding="utf-8")
    assert cli.main(_args(data, reports)) == 1                     # never overwrites
    assert md.read_text(encoding="utf-8") == "tampered\n"


def test_offline_missing_month_exits_2(tmp_path: Path, data: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cli = impl("src.backtest.structure_cli")
    args = _args(data, tmp_path / "reports")
    args[args.index("2025-02")] = "2025-03"
    assert cli.main(args) == 2
    assert "2025-03" in capsys.readouterr().err


def test_corrupt_cache_is_missing_offline(tmp_path: Path, data: Path) -> None:
    cli = impl("src.backtest.structure_cli")
    z = next((data / "history").rglob("BTCUSDT-5m-2025-01.zip"))
    z.write_bytes(z.read_bytes() + b"x")
    assert cli.main(_args(data, tmp_path / "reports")) == 2


def test_refuses_data_dir_inside_repo(tmp_path: Path) -> None:
    cli, cfg = impl("src.backtest.structure_cli"), impl("src.common.config")
    inside = cfg.project_root() / "data"
    assert cli.main(_args(inside, tmp_path / "reports")) == 2


def test_month_range_validation(tmp_path: Path, data: Path) -> None:
    cli = impl("src.backtest.structure_cli")
    assert cli.months("2024-11", "2025-02") == [(2024, 11), (2024, 12), (2025, 1), (2025, 2)]
    with pytest.raises(ValueError):
        cli.months("2025-03", "2025-01")
    with pytest.raises(ValueError):
        cli.months("2025-13", "2025-14")


def test_irregular_rows_are_dropped_and_reported(tmp_path: Path, data: Path) -> None:
    cli = impl("src.backtest.structure_cli")
    z = next((data / "history").rglob("BTCUSDT-5m-2025-01.zip"))
    with zipfile.ZipFile(z) as zf:
        rows = zf.read(zf.namelist()[0]).decode().splitlines()
    o = int(rows[100].split(",")[0])
    rows[100] = f"{o},1,2,0.5,1.5,1.0,{o + 14_838},1,1,0.5,0.5,0"            # truncated outage bar
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("x.csv", "\n".join(rows) + "\n")
    z.write_bytes(buf.getvalue())
    (z.with_name(z.name + ".CHECKSUM")).write_text(f"{hashlib.sha256(buf.getvalue()).hexdigest()}  {z.name}\n")
    reports = tmp_path / "reports"
    assert cli.main(_args(data, reports)) == 0
    md = next(reports.glob("*.md")).read_text(encoding="utf-8")
    assert "irregular rows dropped: 1" in md
