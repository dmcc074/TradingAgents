"""Hyperliquid public market data (02 ADR-0001): WS l2Book + bbo + trades, REST metaAndAssetCtxs poll.

Measured 2026-12-05: l2Book is pushed only every ~10 s, bbo ~3/s, so top-of-book features use bbo.

Public endpoints only, no keys. One RawEvent per WS message (payload = the message ``data``) and one
per coin per context poll. ``event_ts`` = exchange time clamped to ``recv_ts`` (a fast exchange clock
must never look like a future event); the unclamped exchange time stays in the payload.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Sequence

from specs.schemas import RawEvent
from src.common.clock import Clock

UTC = timezone.utc
WS_URL = "wss://api.hyperliquid.xyz/ws"
INFO_URL = "https://api.hyperliquid.xyz/info"


def _ms(ts_ms: int | float) -> datetime:
    return datetime.fromtimestamp(ts_ms / 1000.0, UTC)


class HyperliquidPublicFeed:
    def __init__(self, coins: Sequence[str], *, ws_url: str = WS_URL, info_url: str = INFO_URL, clock: Clock,
                 ctx_poll_s: float = 15.0, stale_after_s: float = 5.0, ping_every_s: float = 30.0) -> None:
        self.coins = list(coins)
        self.ws_url = ws_url
        self.info_url = info_url
        self.clock = clock
        self.ctx_poll_s = ctx_poll_s
        self.stale_after_s = stale_after_s
        self.ping_every_s = ping_every_s
        self._seq = 0

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _event(self, channel: str, symbol: str, exch_ts: datetime | None, payload: dict[str, Any]) -> RawEvent:
        recv = self.clock.now()
        event_ts = min(exch_ts, recv) if exch_ts is not None else recv
        return RawEvent(source="hyperliquid", channel=channel, symbol=symbol, event_ts=event_ts,  # type: ignore[arg-type]
                        recv_ts=recv, seq=self._next_seq(), payload=payload)

    def parse_ws(self, msg: dict[str, Any]) -> list[RawEvent]:
        channel = msg.get("channel")
        data = msg.get("data")
        if channel == "l2Book" and isinstance(data, dict) and data.get("coin") in self.coins:
            return [self._event("l2Book", data["coin"], _ms(data["time"]), {"data": data})]
        if channel == "bbo" and isinstance(data, dict) and data.get("coin") in self.coins:
            return [self._event("bbo", data["coin"], _ms(data["time"]), {"data": data})]
        if channel == "trades" and isinstance(data, list) and data:
            coin = data[0].get("coin")
            if coin in self.coins:
                newest = max(int(t["time"]) for t in data)
                return [self._event("trades", coin, _ms(newest), {"data": data})]
        return []  # subscriptionResponse, pong, other coins

    async def _poll_ctx(self, queue: asyncio.Queue[RawEvent | BaseException]) -> None:
        import httpx

        async with httpx.AsyncClient(timeout=2.0, verify=True) as client:
            while True:
                try:
                    resp = await client.post(self.info_url, json={"type": "metaAndAssetCtxs"})
                    resp.raise_for_status()
                    meta, ctxs = resp.json()
                    for asset, ctx in zip(meta["universe"], ctxs):
                        if asset.get("name") in self.coins:
                            await queue.put(self._event("assetCtx", asset["name"], None, {"ctx": ctx}))
                except (httpx.HTTPError, ValueError, KeyError, TypeError):
                    pass  # ctx staleness is detected downstream (> 120 s → snapshot invalid)
                await asyncio.sleep(self.ctx_poll_s)

    async def stream(self) -> AsyncIterator[RawEvent]:
        import websockets

        queue: asyncio.Queue[RawEvent | BaseException] = asyncio.Queue(maxsize=10_000)
        async with websockets.connect(self.ws_url, open_timeout=10, ping_interval=20, ping_timeout=20,
                                      max_size=2**22) as ws:
            for coin in self.coins:
                for sub in ("l2Book", "bbo", "trades"):
                    await ws.send(json.dumps({"method": "subscribe", "subscription": {"type": sub, "coin": coin}}))

            async def reader() -> None:
                try:
                    while True:
                        raw = await asyncio.wait_for(ws.recv(), timeout=self.stale_after_s)
                        for ev in self.parse_ws(json.loads(raw)):
                            await queue.put(ev)
                except BaseException as exc:  # noqa: BLE001 - forwarded to the consumer
                    await queue.put(ConnectionError(f"hyperliquid ws: {exc!r}") if not isinstance(
                        exc, (ConnectionError, asyncio.CancelledError)) else exc)

            async def pinger() -> None:
                while True:
                    await asyncio.sleep(self.ping_every_s)
                    await ws.send(json.dumps({"method": "ping"}))

            tasks = [asyncio.create_task(reader()), asyncio.create_task(pinger()),
                     asyncio.create_task(self._poll_ctx(queue))]
            try:
                while True:
                    item = await queue.get()
                    if isinstance(item, BaseException):
                        raise item if isinstance(item, ConnectionError) else ConnectionError(repr(item))
                    yield item
            finally:
                for t in tasks:
                    t.cancel()
                for t in tasks:
                    with contextlib.suppress(BaseException):
                        await t
