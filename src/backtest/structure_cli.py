"""W0 structure grid CLI (specs/05_w0_structure_grid.md, specs/06_w0_implementation_plan.md T7). OFFLINE research.

    python -m src.backtest.structure_cli --symbols BTC ETH --from 2023-12 --to 2026-11
        [--data DIR] [--reports-dir reports] [--stride 6] [--seed 0] [--offline]
        [--stops 50,100] [--ratios 2] [--horizons 48]

Downloads checksum-verified Binance spot 5 m monthly klines (public data, no secrets) to
<DATA>/history/binance/spot/klines/<PAIR>/5m/, where <DATA> is --data, else TA_DATA_DIR, else <project>/data.
<DATA> must be outside the repository (which sits in OneDrive on the dev PC).

Writes reports/w0_structure_grid_<from>_<to>_<digest8>.{md,csv} through the guarded create-only writer. The digest
covers the input checksums, grid, cost cases, stride, seed and CODE_VERSION, so identical inputs give the same name:
a re-run that reproduces the files byte for byte exits 0; a mismatch exits 1 and nothing is overwritten.

Exit codes: 0 ok · 1 existing report differs · 2 usage / missing or corrupt data.
It never reads or writes config/ beyond loading config/cost_profiles.toml.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

from src.backtest import structure_grid as sg
from src.backtest.kline_bars import to_bars
from src.common.config import project_root
from src.execution.costs import load_cost_profiles
from src.marketdata import binance_history as bh
from src.review.candidates import write_report

CODE_VERSION = "w0-structure-grid/4"
INTERVAL, INTERVAL_S = "5m", 300
_MONTH = re.compile(r"^(\d{4})-(\d{2})$")


def months(start: str, end: str) -> list[tuple[int, int]]:
    def parse(s: str) -> tuple[int, int]:
        m = _MONTH.match(s)
        if not m or not 1 <= int(m.group(2)) <= 12:
            raise ValueError(f"month must be YYYY-MM, got {s!r}")
        return int(m.group(1)), int(m.group(2))

    a, b = parse(start), parse(end)
    if a > b:
        raise ValueError(f"--from {start} is after --to {end}")
    out, (y, m) = [], a
    while (y, m) <= b:
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _floats(s: str | None, cast):
    return None if s is None else tuple(cast(x) for x in s.split(",") if x.strip())


def _data_dir(arg: Path | None, root: Path) -> Path:
    raw = arg or (Path(os.environ["TA_DATA_DIR"]) if os.environ.get("TA_DATA_DIR") else Path("data"))
    return (raw if raw.is_absolute() else root / raw).resolve()


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _err(msg: str) -> None:
    print(msg, file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m src.backtest.structure_cli", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", nargs="+", default=["BTC", "ETH"])
    ap.add_argument("--from", dest="start", required=True, help="first month, YYYY-MM")
    ap.add_argument("--to", dest="end", required=True, help="last month (complete), YYYY-MM")
    ap.add_argument("--data", type=Path, default=None)
    ap.add_argument("--reports-dir", type=Path, default=None)
    ap.add_argument("--stride", type=int, default=6)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--offline", action="store_true", help="never download; missing or corrupt months → exit 2")
    ap.add_argument("--stops", default=None, help="comma-separated stop bp (default: the full grid)")
    ap.add_argument("--ratios", default=None, help="comma-separated TP/stop ratios")
    ap.add_argument("--horizons", default=None, help="comma-separated horizons in 5 m bars")
    ap.add_argument("--hypothetical-rt-bp", default=None,
                    help="W0b what-if round trips in bp, e.g. 10,20,40 (labelled HYPOTHETICAL; not venue data)")
    try:
        a = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    root = project_root().resolve()
    try:
        span = months(a.start, a.end)
        cells = sg.make_cells(stops_bp=_floats(a.stops, int) or sg.DEFAULT_STOPS_BP,
                              ratios=_floats(a.ratios, float) or sg.DEFAULT_RATIOS,
                              horizons=_floats(a.horizons, int) or sg.DEFAULT_HORIZONS)
        hypo = sg.hypothetical_cases(_floats(a.hypothetical_rt_bp, float) or ())
    except ValueError as exc:
        _err(f"error: {exc}")
        return 2
    if a.stride < 1:
        _err("error: --stride must be ≥ 1")
        return 2
    data = _data_dir(a.data, root)
    if _inside(data, root):
        _err(f"error: data dir {data} is inside the repository; set TA_DATA_DIR or --data to a local path "
             "outside it (e.g. C:\\ta-data\\data)")
        return 2

    pairs = {s.upper(): f"{s.upper()}USDT" for s in a.symbols}
    files: dict[str, list[Path]] = {}
    missing: list[str] = []
    for sym, pair in sorted(pairs.items()):
        cache = data / "history" / "binance" / "spot" / "klines" / pair / INTERVAL
        files[sym] = []
        for y, m in span:
            f = cache / f"{pair}-{INTERVAL}-{y:04d}-{m:02d}.zip"
            if not bh.cached_monthly_valid(f):
                if a.offline:
                    missing.append(f"{pair} {y:04d}-{m:02d}")
                    continue
                print(f"download {pair} {y:04d}-{m:02d}", file=sys.stderr)
                try:
                    f = bh.download_monthly("spot", pair, INTERVAL, y, m, cache)
                except Exception as exc:                       # noqa: BLE001  (report and stop, never guess)
                    _err(f"error: download failed for {pair} {y:04d}-{m:02d}: {type(exc).__name__}: {exc}")
                    return 2
            files[sym].append(f)
    if missing:
        _err("error: missing or corrupt cached months (offline): " + ", ".join(missing))
        return 2

    bars, n_gaps, n_dropped = {}, 0, 0
    try:
        for sym in sorted(files):
            kl = []
            for f in files[sym]:
                ks, dropped = bh.parse_klines_lenient(f, INTERVAL_S)   # outage bars dropped → gaps (specs/08)
                kl += ks
                n_dropped += dropped
            if any(b.open_ts <= a_.open_ts for a_, b in zip(kl, kl[1:])):
                raise bh.DataIntegrityError(f"{sym}: months overlap or are out of order")
            n_gaps += len(bh.find_gaps(kl, INTERVAL_S))
            bars[sym] = to_bars(kl, sym, INTERVAL_S)
    except bh.DataIntegrityError as exc:
        _err(f"error: {exc}")
        return 2

    costs = sg.cost_cases(load_cost_profiles(root / "config" / "cost_profiles.toml")) + hypo
    digest_src = {
        "code": CODE_VERSION, "stride": a.stride, "seed": a.seed,
        "cells": [[c.side, c.stop_bp, c.tp_ratio, c.horizon] for c in cells],
        "costs": [[c.name, c.entry_bp, c.tp_exit_bp, c.stop_exit_bp, c.time_exit_bp, c.hypothetical]
                  for c in costs],
        "inputs": [[f.name, (f.with_name(f.name + ".CHECKSUM")).read_text(encoding="ascii").split()[0]]
                   for sym in sorted(files) for f in files[sym]],
    }
    digest = hashlib.sha256(json.dumps(digest_src, sort_keys=True).encode()).hexdigest()
    grid = sg.run_grid(bars, cells, costs, stride=a.stride, seed=a.seed)
    meta = {"symbols": ",".join(sorted(bars)), "months": f"{a.start} to {a.end} ({len(span)})",
            "bars": sum(len(b) for b in bars.values()), "gaps": n_gaps, "dropped_rows": n_dropped, "stride": a.stride, "digest": digest[:16]}
    outputs = {"md": sg.render_markdown(grid, meta), "csv": sg.render_csv(grid)}

    reports = (a.reports_dir or root / "reports").resolve()
    reports.mkdir(parents=True, exist_ok=True)
    stem = f"w0_structure_grid_{a.start}_{a.end}_{digest[:8]}"
    rc = 0
    for ext, text in outputs.items():
        target = reports / f"{stem}.{ext}"
        if target.exists():
            same = target.read_bytes() == text.encode("utf-8")
            print(f"{'unchanged' if same else 'DIFFERS (not overwritten)'}: {target}", file=sys.stderr)
            rc = rc or (0 if same else 1)
            continue
        write_report(target.name, text, reports_dir=reports)
        print(f"wrote {target}")
    counts = {v: sum(1 for r in grid.results if r.symbol == "ALL" and r.verdict == v)
              for v in ("CANDIDATE", "MARGINAL", "INFEASIBLE")}
    print(f"pooled cells: {counts}; gaps: {n_gaps}; irregular rows dropped: {n_dropped}; digest {digest[:16]}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
