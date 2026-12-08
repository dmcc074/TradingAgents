"""R1 report (T6) and CLI (T7). No network: --offline over a synthetic, checksummed 5 m + 1 d cache."""

from __future__ import annotations

import hashlib
import io
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from tests.conftest import impl
from tests.unit.backtest.test_regime_timing import _cost, _series

UTC = timezone.utc
META = {"symbols": "BTC,ETH", "days": 1, "cross_check": "x", "dropped_rows": 0, "short_days": 0,
        "digest": "d", "fee_source": "https://example.invalid/fees (retrieved 2026-12-07)"}


@pytest.fixture(scope="module")
def res():
    rt = impl("src.backtest.regime_timing")
    out = rt.run({"BTC": _series(1), "ETH": _series(2)},
                 [_cost("hl_spot_maker_in", 6.5), _cost("hl_spot_taker", 8.0), _cost("uk_spot_market", 81.0, False)],
                 end=date(2020, 8, 20), seed=0, n_boot=200)
    return rt, out


def test_report_contents(res) -> None:
    rt, r = res
    md = rt.render_markdown(r, META)
    for needle in ("pre-registered", "specs/10", "## verdicts", "supplementary", "limitations", "survivorship",
                   "capital gains tax", "hypothetical", "https://example.invalid/fees", "leave-one-year-out",
                   "98.75 %"):
        assert needle in md.lower(), needle
    for rule in rt.RULES:
        assert f"| {rule} | {r.verdicts[rule][0]} |" in md
    assert "GO" not in md.split()


def test_report_and_csv_deterministic(res) -> None:
    rt, r = res
    assert rt.render_markdown(r, META) == rt.render_markdown(r, META)
    csv = rt.render_csv(r).splitlines()
    head = csv[0].split(",")
    assert head[:3] == ["cost", "strategy", "series"]
    for col in ("sharpe", "max_dd", "d_sharpe", "d_sharpe_lo", "d_sharpe_hi", "d_maxdd", "d_maxdd_lo", "d_maxdd_hi"):
        assert col in head
    i = head.index("d_sharpe")
    for row in csv[1:]:
        f = row.split(",")
        assert (f[i] == "") == (f[1] in ("hold", "cash"))
    assert len(csv) - 1 == 3 * (len(rt.RULES) + 2) * 3                 # costs × strategies × series


# ----------------------------------------------------------------------------- CLI
def _tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(root)).encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def _write(dest: Path, name: str, rows: list[str]) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("x.csv", "\n".join(rows) + "\n")
    dest.mkdir(parents=True, exist_ok=True)
    (dest / name).write_bytes(buf.getvalue())
    (dest / (name + ".CHECKSUM")).write_text(f"{hashlib.sha256(buf.getvalue()).hexdigest()}  {name}\n")


def _months(a: tuple[int, int], b: tuple[int, int]):
    y, m = a
    while (y, m) <= b:
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def _make_cache(root: Path, first=(2017, 8), last=(2018, 10)) -> None:
    for s, pair in enumerate(("BTCUSDT", "ETHUSDT")):
        rng = np.random.default_rng(100 + s)
        px = 100.0
        for y, m in _months(first, last):
            start = datetime(y, m, 17 if (y, m) == first else 1, tzinfo=UTC)
            end = datetime(y + (m == 12), 1 if m == 12 else m + 1, 1, tzinfo=UTC)
            n = int((end - start).total_seconds() // 300)
            rets = rng.normal(0.00002, 0.002, n)
            closes = px * np.exp(np.cumsum(rets))
            opens = np.concatenate([[px], closes[:-1]])
            px = float(closes[-1])
            t0 = int(start.timestamp()) * 1000
            rows5, daily = [], {}
            for i in range(n):
                t = t0 + i * 300_000
                o, c = opens[i], closes[i]
                hi, lo = max(o, c) * 1.0005, min(o, c) * 0.9995
                rows5.append(f"{t},{o:.8f},{hi:.8f},{lo:.8f},{c:.8f},1.0,{t + 299_999},1.0,5,0.5,0.5,0")
                d = t - t % 86_400_000
                if d not in daily:
                    daily[d] = [o, hi, lo, c]
                else:
                    daily[d] = [daily[d][0], max(daily[d][1], hi), min(daily[d][2], lo), c]
            base = root / "history" / "binance" / "spot" / "klines" / pair
            _write(base / "5m", f"{pair}-5m-{y:04d}-{m:02d}.zip", rows5)
            rows1 = [f"{d},{v[0]:.8f},{v[1]:.8f},{v[2]:.8f},{v[3]:.8f},1.0,{d + 86_399_999},1.0,5,0.5,0.5,0"
                     for d, v in sorted(daily.items())]
            _write(base / "1d", f"{pair}-1d-{y:04d}-{m:02d}.zip", rows1)


@pytest.fixture(scope="module")
def cache(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("r1cache") / "ta-data"
    _make_cache(root)
    return root


def _args(data: Path, reports: Path, *extra: str) -> list[str]:
    return ["--from", "2017-08", "--to", "2018-10", "--data", str(data), "--reports-dir", str(reports),
            "--offline", "--n-boot", "50", *extra]


def test_cli_offline_run(tmp_path: Path, cache: Path) -> None:
    cli, cfg = impl("src.backtest.regime_cli"), impl("src.common.config")
    config_dir = cfg.project_root() / "config"
    before = _tree_digest(config_dir)
    reports = tmp_path / "reports"
    assert cli.main(_args(cache, reports)) == 0
    md = next(reports.glob("r1_regime_timing_2017-08_2018-10_*.md")).read_text(encoding="utf-8")
    assert "## Verdicts" in md and "max relative close difference" in md
    assert next(reports.glob("r1_regime_timing_*.csv")).stat().st_size > 0
    assert _tree_digest(config_dir) == before
    files = {p.name: p.read_bytes() for p in reports.iterdir()}
    assert cli.main(_args(cache, reports)) == 0                        # identical re-run: no-op
    assert {p.name: p.read_bytes() for p in reports.iterdir()} == files


def test_cli_missing_month_and_repo_data_dir(tmp_path: Path, cache: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cli, cfg = impl("src.backtest.regime_cli"), impl("src.common.config")
    args = _args(cache, tmp_path / "r")
    args[args.index("2018-10")] = "2018-11"
    assert cli.main(args) == 2 and "2018-11" in capsys.readouterr().err
    assert cli.main(_args(cfg.project_root() / "data", tmp_path / "r2")) == 2


def test_import_boundaries_for_r1() -> None:
    impl("src.backtest.regime_cli")
    from tests.unit.test_import_boundaries import ROOT, _hits, _imports

    banned = ("src.backtest.regime_timing", "src.backtest.regime_cli", "src.backtest.daily_bars")
    for pkg in ("trader", "risk", "execution", "reflex", "state", "recorder", "marketdata"):
        for path in (ROOT / "src" / pkg).rglob("*.py"):
            assert not _hits(_imports(path), banned), path
