"""Main runner: the autonomous paper trader.

    python -m src.main                 # paper trading on live public market data (default, the only mode)
    python -m src.main --print-config  # show the resolved, secret-free configuration and exit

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
    logging.getLogger("ta").info("starting trader: EXECUTION_MODE=%s", settings.execution_mode.value)
    from src.trader.main import run

    return run(env, root)


if __name__ == "__main__":
    raise SystemExit(main())
