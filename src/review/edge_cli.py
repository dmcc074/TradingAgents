"""Gate 4a edge report: every replay arm × cost profile on RECORDED events → ``reports/04a_edge_eval.md``.

    python -m src.review.edge_cli EVENTS_DIR [--profiles uk_spot_market,perps] [--arms random,rule_baseline,jev-cache]
                                             [--cache data/jev_cache.sqlite3] [--min-trades 100]

Offline only: no Jev network calls (the jev-cache arm answers from the response cache; a miss falls back to hold).
Writes replay journals under ``data/replays/`` and the report under ``reports/``; never touches ``config/`` or
the live journal. It never prints GO: below ``--min-trades`` per arm the verdict is INSUFFICIENT SAMPLE, and
above it the go/no-go stays the operator's decision (spec 03 Task 4a-6).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

from specs.schemas import CostScenario, RiskLimits, StrategyConfig
from src.backtest.arms import ARMS, build_reflex
from src.backtest.replay import ReplayResult, run_replay
from src.common.clock import ReplayClock
from src.common.config import project_root
from src.execution.costs import load_cost_profiles
from src.marketdata.event_store import list_event_files
from src.review.edge_eval import EdgeReport, evaluate_arms

UTC = timezone.utc
DEFAULT_MIN_TRADES = 100          # spec 01 §9 item 16: the promotion criterion is ≥ 100 trades
INSUFFICIENT = "INSUFFICIENT SAMPLE"
NO_JEV = "NO JEV ARM"
OPERATOR = "SAMPLE SUFFICIENT: operator go/no-go"


@dataclass(frozen=True)
class JournalRates:
    decisions: int
    gate_passed: int
    abstained: int
    mean_disagreement: float | None

    @property
    def gate_pass_rate(self) -> float | None:
        return self.gate_passed / self.decisions if self.decisions else None

    @property
    def abstention_rate(self) -> float | None:
        return self.abstained / self.decisions if self.decisions else None


def journal_rates(path: Path) -> JournalRates:
    """Gate pass, abstention and ensemble-disagreement rates from a replay journal (opened read-only)."""
    db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    try:
        n, abst, dis = db.execute("SELECT COUNT(*), SUM(abstain_reason IS NOT NULL), AVG(direction_disagreement) "
                                  "FROM decisions").fetchone()
        passed = db.execute("SELECT COUNT(*) FROM gate_results WHERE passed = 1").fetchone()[0]
    finally:
        db.close()
    return JournalRates(decisions=n or 0, gate_passed=passed or 0, abstained=abst or 0, mean_disagreement=dis)


async def run_matrix(files: Sequence[Path], arms: Sequence[str], profiles: Mapping[str, CostScenario], *,
                     out_dir: Path, seed: int = 7, cache_path: Path | None = None) -> dict[str, ReplayResult]:
    """One replay per arm × profile, each with a fresh Reflex client and its own journal under ``out_dir``."""
    results: dict[str, ReplayResult] = {}
    for arm in arms:
        for name, profile in profiles.items():
            reflex = build_reflex(arm, ReplayClock(datetime(2000, 1, 1, tzinfo=UTC)), seed=seed,
                                  cache_path=cache_path)
            results[f"{arm}/{name}"] = await run_replay(
                files, reflex, profile=profile, strategy=StrategyConfig(cost_profile=name), limits=RiskLimits(),
                journal_path=out_dir / f"{arm}_{name}.sqlite3")
    return results


def verdict(report: EdgeReport, *, min_trades: int) -> str:
    if not any(a.key.startswith("jev-cache/") for a in report.arms):
        return NO_JEV
    if not report.arms or min(a.n_trades for a in report.arms) < min_trades:
        return INSUFFICIENT
    return OPERATOR


def _f(x: float | None, nd: int = 2) -> str:
    return "n/a" if x is None else f"{x:.{nd}f}"


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def render_report(report: EdgeReport, rates: Mapping[str, JournalRates], results: Mapping[str, ReplayResult], *,
                  min_trades: int, events_dir: Path, n_files: int, generated: datetime) -> str:
    v = verdict(report, min_trades=min_trades)
    lines = [
        "# Gate 4a: edge evaluation",
        "",
        f"- Generated: {generated.strftime('%Y-%m-%dT%H:%M:%SZ')}",
        f"- Events: `{events_dir}` ({n_files} files)",
        f"- Minimum trades per arm for a go/no-go: {min_trades}",
        f"- **Verdict: {v}**",
        "",
    ]
    if v == INSUFFICIENT:
        lines += ["At least one arm has fewer trades than the minimum. Do not draw a conclusion from this report; "
                  "keep recording and re-run it.", ""]
    elif v == NO_JEV:
        lines += ["No jev-cache arm was run (no response cache), so Jev's edge cannot be judged.", ""]
    else:
        lines += ["The sample is large enough to judge. The go/no-go is the operator's decision; this report "
                  "never decides it.", ""]
    lines += [
        "| Arm / profile | Trades | Mean PnL / trade | 95% CI (bootstrap) | Final equity | Decisions | Gate pass "
        "| Abstain | Mean dir. disagreement | Causality violations |",
        "|---|---:|---:|---|---:|---:|---:|---:|---:|---:|",
    ]
    for a in report.arms:
        r, res = rates[a.key], results[a.key]
        ci = "n/a" if a.ci95 is None else f"[{a.ci95[0]:.2f}, {a.ci95[1]:.2f}]"
        lines.append(f"| {a.key} | {a.n_trades} | {_f(a.mean_pnl)} | {ci} | {a.final_equity:.2f} | {r.decisions} "
                     f"| {_pct(r.gate_pass_rate)} | {_pct(r.abstention_rate)} | {_f(r.mean_disagreement, 3)} "
                     f"| {res.causality_violations} |")
    lines += [
        "",
        "Notes:",
        "- PnL is net of the profile's fees and slippage, in account currency (starting equity 10,000).",
        "- jev-cache answers only from cached live responses. A cache miss falls back to hold and counts as an "
        "abstention, so a high abstention rate means the cache does not cover these events.",
        "- Any causality violation invalidates the run.",
        "",
    ]
    return "\n".join(lines)


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m src.review.edge_cli", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("events", type=Path)
    ap.add_argument("--profiles", default=None, help="comma-separated; default: every profile in cost_profiles.toml")
    ap.add_argument("--arms", default=None, help=f"comma-separated from {','.join(ARMS)}; default: random, "
                                                 "rule_baseline, and jev-cache when the cache exists")
    ap.add_argument("--cache", type=Path, default=None, help="Jev response cache (default data/jev_cache.sqlite3)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--min-trades", type=int, default=DEFAULT_MIN_TRADES)
    ap.add_argument("--out", type=Path, default=None, help="report path (default reports/04a_edge_eval.md)")
    ap.add_argument("--replays-dir", type=Path, default=None, help="default data/replays")
    a = ap.parse_args(argv)
    root = project_root()

    all_profiles = load_cost_profiles(root / "config" / "cost_profiles.toml")
    names = [p.strip() for p in a.profiles.split(",")] if a.profiles else sorted(all_profiles)
    unknown = [n for n in names if n not in all_profiles]
    if unknown:
        ap.error(f"unknown cost profile(s) {unknown}; known: {sorted(all_profiles)}")
    cache = a.cache or root / "data" / "jev_cache.sqlite3"
    if a.arms:
        arms = [x.strip() for x in a.arms.split(",")]
        bad = [x for x in arms if x not in ARMS]
        if bad:
            ap.error(f"unknown arm(s) {bad}; known: {list(ARMS)}")
        if "jev-cache" in arms and not cache.exists():
            ap.error(f"jev-cache arm requested but the cache does not exist: {cache}")
    else:
        arms = ["random", "rule_baseline"] + (["jev-cache"] if cache.exists() else [])

    files = list_event_files(a.events)
    if not files:
        ap.error(f"no event files under {a.events}")
    now = datetime.now(UTC)
    out_dir = (a.replays_dir or root / "data" / "replays") / f"edge_{now.strftime('%Y%m%dT%H%M%SZ')}"
    results = asyncio.run(run_matrix(files, arms, {n: all_profiles[n] for n in names}, out_dir=out_dir,
                                     seed=a.seed, cache_path=cache))
    report = evaluate_arms(results)
    rates = {k: journal_rates(r.journal_path) for k, r in results.items()}
    text = render_report(report, rates, results, min_trades=a.min_trades, events_dir=a.events, n_files=len(files),
                         generated=now)
    out = a.out or root / "reports" / "04a_edge_eval.md"
    _write_atomic(out, text)
    print(f"{verdict(report, min_trades=a.min_trades)}: {len(results)} runs, report={out}, journals={out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
