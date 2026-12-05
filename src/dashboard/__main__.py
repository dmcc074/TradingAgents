"""``python -m src.dashboard``: serve the read-only dashboard on 127.0.0.1 (DASHBOARD_HOST / DASHBOARD_PORT)."""

from __future__ import annotations

import sys

from src.common.errors import ConfigError
from src.dashboard.app import main

if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"dashboard refused to start: {exc}", file=sys.stderr)
        sys.exit(2)
