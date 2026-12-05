"""python -m src.backtest EVENTS_DIR --arm {random,rule_baseline,jev-cache} [--profile uk_spot_market]

Offline replay of recorded (or synthetic) events through the production pipeline. Writes its own journal under
data/replays/; never touches the live journal or config/.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
from pathlib import Path

from specs.schemas import MapperThresholds, ReflexConfig, RiskLimits, StrategyConfig
from src.backtest.controls import RandomReflex
from src.backtest.replay import run_replay
from src.common.clock import ReplayClock
from src.common.config import project_root
from src.execution.costs import load_cost_profiles
from src.marketdata.event_store import list_event_files
from src.reflex.cache import ResponseCache
from src.reflex.offline import cached_replay_reflex
from src.reflex.rule_baseline import RuleBaselineReflex

UTC = timezone.utc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m src.backtest", description=__doc__)
    ap.add_argument("events", type=Path)
    ap.add_argument("--arm", choices=["random", "rule_baseline", "jev-cache"], default="rule_baseline")
    ap.add_argument("--profile", default="uk_spot_market")
    ap.add_argument("--cache", type=Path, default=None, help="Jev response cache (jev-cache arm)")
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args(argv)
    root = project_root()
    profile = load_cost_profiles(root / "config" / "cost_profiles.toml")[a.profile]
    clock = ReplayClock(datetime(2000, 1, 1, tzinfo=UTC))
    if a.arm == "random":
        reflex = RandomReflex(a.seed, clock)
    elif a.arm == "rule_baseline":
        reflex = RuleBaselineReflex(clock=clock)
    else:
        reflex = cached_replay_reflex(ResponseCache(a.cache or root / "data" / "jev_cache.sqlite3"), ReflexConfig(),
                                      MapperThresholds(), clock)
    files = list_event_files(a.events) or sorted(a.events.rglob("*.jsonl.gz"))
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = root / "data" / "replays" / f"{a.arm}_{a.profile}_{stamp}.sqlite3"
    r = asyncio.run(run_replay(files, reflex, profile=profile, strategy=StrategyConfig(cost_profile=a.profile),
                               limits=RiskLimits(), journal_path=out))
    print(f"{a.arm}/{a.profile}: decisions={r.decisions} trades={len(r.trades)} fills={len(r.fills)} "
          f"final_equity={r.final_equity:.2f} causality_violations={r.causality_violations} journal={out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
