"""Main runner: the autonomous paper trader.

    python -m src.main                 # paper trading on live public market data (default, the only mode)
    python -m src.main --print-config  # show the resolved, secret-free configuration and exit
    python -m src.main --reset-state --confirm   # archive the saved restart state (ladder + paper account)
    python -m src.main --status [--json]         # read-only health check; exit 0 healthy, 1 needs attention

EXECUTION_MODE defaults strictly to ``paper``: only the exact lowercase value "live" requests live, and live is
refused in this build (no live exchange adapter until the operator selects a venue; live_guard always fails).
Secrets are read from the environment or .env and are never printed or logged.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from typing import Mapping

from src.common.config import load_settings, project_root, read_dotenv


def _env(root) -> dict[str, str]:
    return {**read_dotenv(root / ".env"), **os.environ}          # process env wins over .env


def main(argv: list[str] | None = None, *, env: Mapping[str, str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m src.main", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--print-config", action="store_true", help="print the resolved configuration and exit")
    ap.add_argument("--reset-state", action="store_true",
                    help="archive and clear the saved restart state (needs --confirm); next start is a fresh account")
    ap.add_argument("--confirm", action="store_true", help="confirm --reset-state")
    ap.add_argument("--status", action="store_true", help="read-only health check (exit 1 = needs attention)")
    ap.add_argument("--json", action="store_true", help="with --status: machine-readable output")
    ap.add_argument("--log-level", default="INFO")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):           # Windows cp1252 consoles must never crash on log text
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    logging.basicConfig(level=args.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s %(message)s",
                        stream=sys.stderr)
    root = project_root()
    env = dict(env) if env is not None else _env(root)
    settings = load_settings(env, root)
    if args.print_config:
        print(json.dumps({
            "execution_mode": settings.execution_mode.value,
            "live_trading_confirmed": settings.live_trading_confirmed,
            "cost_profile": settings.strategy.cost_profile,
            "shorts_allowed": settings.strategy.shorts_allowed,
            "kill_switch_path": str(settings.kill_switch_path),
            "data_dir": str(settings.data_dir),
            "jev_api_key_configured": bool(env.get("TYPESAFE_API_KEY")),
        }, indent=2))
        return 0
    if args.status:
        from src.trader.status import run_status

        return run_status(settings, as_json=args.json)
    if args.reset_state:
        return _reset_state(settings, confirm=args.confirm)
    logging.getLogger("ta").info("starting trader: EXECUTION_MODE=%s", settings.execution_mode.value)
    from src.trader.main import run

    return run(env, root)


def _reset_state(settings, *, confirm: bool) -> int:
    from datetime import datetime, timezone

    from src.common.journal import Journal

    if not confirm:
        print("refusing: --reset-state discards the drawdown/daily-loss history and the paper account; "
              "add --confirm", file=sys.stderr)
        return 2
    path = settings.data_dir / "journal.sqlite3"
    if not path.is_file():
        print(f"no journal at {path}: nothing to reset")
        return 0
    j = Journal(path)
    j.start_sync()
    try:
        done = j.reset_state(datetime.now(timezone.utc))
    finally:
        j.close_sync()
    print("saved restart state archived to trader_state_archive and cleared" if done else "no saved restart state")
    if settings.kill_switch_path.exists():
        print(f"note: the kill switch is still tripped ({settings.kill_switch_path}); remove it after review")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
