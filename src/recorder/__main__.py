"""python -m src.recorder [--config config/recorder.toml] [--data DIR]

Standalone 24/7 collector (Ubuntu systemd unit: deploy/ubuntu/ta-recorder.service). Never trades.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
import tomllib
from pathlib import Path

from src.common.clock import LiveClock
from src.common.config import project_root
from src.common.tls import install_system_trust
from src.marketdata.event_store import EventWriter
from src.marketdata.hyperliquid_public import INFO_URL, WS_URL, HyperliquidPublicFeed
from src.recorder.service import RecorderService
from src.recorder.status import StatusReporter


def _load(path: Path) -> dict:
    if not path.is_file():
        return {}
    with path.open("rb") as fh:
        return tomllib.load(fh).get("recorder", {})


async def _main(cfg: dict, data_dir: Path) -> None:
    clock = LiveClock()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):  # Windows: Ctrl+C raises KeyboardInterrupt instead
            pass
    feed = HyperliquidPublicFeed(cfg.get("coins", ["BTC", "ETH"]), ws_url=cfg.get("ws_url", WS_URL),
                                 info_url=cfg.get("info_url", INFO_URL), clock=clock,
                                 ctx_poll_s=float(cfg.get("ctx_poll_s", 15.0)))
    writer = EventWriter(data_dir / "events", clock)
    status = StatusReporter(data_dir / "recorder" / "status.json", clock, every_s=float(cfg.get("status_every_s", 30)))
    service = RecorderService(feed, writer, status, clock)
    status_task = asyncio.create_task(status.run(stop))
    try:
        await service.run(stop)
    finally:
        stop.set()
        await status_task
        writer.close()


def main(argv: list[str] | None = None) -> int:
    root = project_root()
    p = argparse.ArgumentParser(prog="python -m src.recorder")
    p.add_argument("--config", type=Path, default=root / "config" / "recorder.toml")
    p.add_argument("--data", type=Path, default=None)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = _load(args.config)
    data_dir = args.data or Path(cfg.get("data_dir", "data"))
    if not data_dir.is_absolute():
        data_dir = root / data_dir
    install_system_trust()
    try:
        asyncio.run(_main(cfg, data_dir))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
