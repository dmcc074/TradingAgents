"""File-based kill switch (CLAUDE.md). Path MUST be absolute (resolved against the project root by config)."""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable

from src.common.errors import ConfigError, KillSwitchError


class KillSwitch:
    def __init__(self, path: Path) -> None:
        path = Path(path)
        if not path.is_absolute():
            raise ConfigError(f"KILL_SWITCH_PATH must be absolute (got {path!s})")
        self.path = path

    def check_armed(self) -> None:
        parent = self.path.parent
        if not parent.is_dir():
            raise KillSwitchError(f"kill-switch directory missing: {parent}")
        if not os.access(parent, os.W_OK):
            raise KillSwitchError(f"kill-switch directory not writable: {parent}")

    def is_tripped(self) -> bool:
        return self.path.exists()

    def trip(self, reason: str) -> None:
        """Atomic and idempotent: the first trip's reason is kept; later trips are no-ops."""
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            return
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"{datetime.now(timezone.utc).isoformat()} {reason}\n")
            fh.flush()
            os.fsync(fh.fileno())

    async def watch(self, on_trip: Callable[[], Awaitable[None]], interval_s: float = 1.0) -> None:
        while not self.is_tripped():
            await asyncio.sleep(interval_s)
        await on_trip()
