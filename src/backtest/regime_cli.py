"""R1 regime timing CLI (specs/10, specs/11 T7). OFFLINE research; public data only.

    python -m src.backtest.regime_cli --from 2017-08 --to 2026-10 [--data DIR] [--reports-dir reports]
        [--offline] [--seed 0] [--n-boot 5000]

Reads checksum-verified Binance spot 5 m klines (and 1 d klines for the cross-check) from
<DATA>/history/binance/spot/klines/<PAIR>/{5m,1d}/, downloading missing months unless --offline. Writes
reports/r1_regime_timing_<from>_<to>_<digest8>.{md,csv} create-only. Exit codes: 0 ok · 1 existing report differs ·
2 usage / missing or corrupt data.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from src.backtest import regime_timing as rt
from src.backtest.daily_bars import aggregate_daily, cross_check, patch_from_reference
from src.backtest.structure_cli import _data_dir, _inside, months
from src.backtest.structure_grid import CostCase, cost_cases
from src.common.config import project_root
from src.execution.costs import load_cost_profiles
from src.marketdata import binance_history as bh
from src.review.candidates import write_report

CODE_VERSION = "r1-regime-timing/2"
PAIRS = {"BTC": "BTCUSDT", "ETH": "ETHUSDT"}
# Hyperliquid base-tier spot fees (maker 4.0 bp, taker 7.0 bp) + the repo's 1 bp slippage assumption; spec 10 §4.
FEE_SOURCE = "https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees (retrieved 2026-12-07)"
HL_CASES = (("hl_spot_maker_in", 6.5), ("hl_spot_taker", 8.0))


def _err(msg: str) -> None:
    print(msg, file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m src.backtest.regime_cli", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="start", default="2017-08")
    ap.add_argument("--to", dest="end", default="2026-10")
    ap.add_argument("--data", type=Path, default=None)
    ap.add_argument("--reports-dir", type=Path, default=None)
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--n-boot", type=int, default=rt.N_BOOT)
    try:
        a = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    root = project_root().resolve()
    try:
        span = months(a.start, a.end)
    except ValueError as exc:
        _err(f"error: {exc}")
        return 2
    data = _data_dir(a.data, root)
    if _inside(data, root):
        _err(f"error: data dir {data} is inside the repository; use a local path outside it")
        return 2

    files: dict[tuple[str, str], list[Path]] = {}
    missing = []
    for sym, pair in PAIRS.items():
        for iv in ("5m", "1d"):
            cache = data / "history" / "binance" / "spot" / "klines" / pair / iv
            files[(sym, iv)] = []
            for y, m in span:
                f = cache / f"{pair}-{iv}-{y:04d}-{m:02d}.zip"
                if not bh.cached_monthly_valid(f):
                    if a.offline:
                        missing.append(f"{pair} {iv} {y:04d}-{m:02d}")
                        continue
                    try:
                        f = bh.download_monthly("spot", pair, iv, y, m, cache)
                    except Exception as exc:                       # noqa: BLE001
                        _err(f"error: download failed for {pair} {iv} {y:04d}-{m:02d}: {type(exc).__name__}")
                        return 2
                files[(sym, iv)].append(f)
    if missing:
        _err("error: missing or corrupt cached months (offline): " + ", ".join(missing))
        return 2

    daily, checks, dropped, short, patched = {}, [], 0, 0, []
    try:
        for sym in PAIRS:
            kl = []
            for f in files[(sym, "5m")]:
                ks, n = bh.parse_klines_lenient(f, 300)
                kl += ks
                dropped += n
            bars, _ = aggregate_daily(kl, allow_missing_days=True)
            ref = [k for f in files[(sym, "1d")] for k in bh.parse_klines(f, 86_400)]
            cc = cross_check(bars, ref)
            bars, fixed = patch_from_reference(bars, ref, min_n=144)
            short += sum(0 < b.n_5m < 288 for b in bars)
            patched += [f"{sym} {d}" for d in fixed]
            checks.append(f"{sym}: max relative close difference {cc.max_rel:.2e}, p99 {cc.p99_rel:.2e}, "
                          f"{len(cc.flagged)} days > 0.10 % ({cc.n_compared} compared)")
            daily[sym] = bars
    except bh.DataIntegrityError as exc:
        _err(f"error: {exc}")
        return 2
    first = max(d[0].day for d in daily.values())
    last = min(d[-1].day for d in daily.values())
    daily = {s: [b for b in d if first <= b.day <= last] for s, d in daily.items()}

    profiles = {c.name: c for c in cost_cases(load_cost_profiles(root / "config" / "cost_profiles.toml"))}
    costs = [CostCase(n, leg, leg, leg, leg, hypothetical=True) for n, leg in HL_CASES]
    costs += [profiles[n] for n in ("uk_spot_limit", "uk_spot_market") if n in profiles]
    try:
        res = rt.run(daily, costs, end=last, seed=a.seed, n_boot=a.n_boot)
    except ValueError as exc:
        _err(f"error: {exc}")
        return 2

    digest_src = {"code": CODE_VERSION, "seed": a.seed, "n_boot": a.n_boot,
                  "costs": [[c.name, c.entry_bp] for c in costs],
                  "inputs": [[f.name, f.with_name(f.name + ".CHECKSUM").read_text(encoding="ascii").split()[0]]
                             for key in sorted(files) for f in files[key]]}
    digest = hashlib.sha256(json.dumps(digest_src, sort_keys=True).encode()).hexdigest()
    meta = {"symbols": ",".join(PAIRS), "days": len(next(iter(daily.values()))), "cross_check": "; ".join(checks),
            "dropped_rows": dropped, "short_days": short,
            "patched": ", ".join(patched) or "none", "digest": digest[:16], "fee_source": FEE_SOURCE}
    outputs = {"md": rt.render_markdown(res, meta), "csv": rt.render_csv(res)}
    reports = (a.reports_dir or root / "reports").resolve()
    reports.mkdir(parents=True, exist_ok=True)
    stem = f"r1_regime_timing_{a.start}_{a.end}_{digest[:8]}"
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
    print("verdicts: " + "; ".join(f"{r}={res.verdicts[r][0]}" for r in rt.RULES))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
