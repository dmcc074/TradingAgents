"""TLS trust (CLAUDE.md environment note): use the OS trust store; never disable verification."""

from __future__ import annotations

import asyncio
from typing import Sequence

_installed = False


def install_system_trust() -> None:
    """Make every ssl.SSLContext use the OS trust store (works behind TLS-inspecting proxies)."""
    global _installed
    if _installed:
        return
    import truststore

    truststore.inject_into_ssl()
    _installed = True


async def tls_self_test(urls: Sequence[str], timeout_s: float = 5.0) -> dict[str, bool]:
    """HEAD each URL with verification ON; True only if the TLS handshake and request succeed."""
    import httpx

    install_system_trust()
    results: dict[str, bool] = {}

    async def probe(client: httpx.AsyncClient, url: str) -> None:
        try:
            await client.head(url)
            results[url] = True
        except httpx.HTTPError:
            results[url] = False

    async with httpx.AsyncClient(timeout=timeout_s, verify=True) as client:
        await asyncio.gather(*(probe(client, u) for u in urls))
    return results
