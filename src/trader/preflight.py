"""Preflight (02 §5.8): TLS, clock skew vs. the exchange, config invariants, kill switch armed, data dir, Jev auth.

Paper mode turns most failures into warnings (the process still starts, possibly DEGRADED); live would REFUSE,
but live is unreachable in this build anyway.
"""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from typesafe_sdk.constants import DEFAULT_BASE_URL as JEV_URL

from src.common.config import Settings
from src.common.errors import ConfigError, KillSwitchError
from src.common.tls import tls_self_test
from src.risk.kill_switch import KillSwitch
from src.risk.limits import load_risk_limits

INFO_URL = "https://api.hyperliquid.xyz/info"
MAX_SKEW_MS = 500
SKEW_SAMPLES = 7        # specs/18 D1: minimum of 7 l2Book samples
SKEW_MIN_OK = 4         # fewer good samples → raise (fail closed)
SKEW_GAP_S = 0.5        # spacing, so samples see different book updates


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str
    critical: bool = False


@dataclass(frozen=True)
class PreflightReport:
    checks: tuple[Check, ...]

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks if c.critical)

    @property
    def degraded(self) -> bool:
        return any(not c.ok for c in self.checks)


def apply_preflight_warnings(pipeline: Any, report: PreflightReport) -> None:
    """Map failed non-critical checks to DEGRADED reasons. Clock skew gets its own RECOVERABLE reason ("clock",
    cleared by the periodic ClockSkewMonitor); every other warning is "preflight" (sticky until restart)."""
    failed = [c for c in report.checks if not c.ok]
    clock = [c for c in failed if c.name == "clock_skew"]
    other = [c for c in failed if c.name != "clock_skew"]
    if clock:
        pipeline.degrade("clock", clock[0].detail)
    if other:
        pipeline.degrade("preflight", "warnings: " + ", ".join(c.name for c in other))


SERVER_DATA_HINT = "On the server set TA_DATA_DIR=/var/lib/tradingagents/data in /etc/tradingagents/trader.env."


def data_dir_problem(path: Path) -> str | None:
    """None if ``path`` exists (created if needed) and is writable; otherwise one actionable sentence (specs/18 B)."""
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return f"data dir {path} cannot be created ({exc.strerror or exc}). {SERVER_DATA_HINT}"
    if not os.access(path, os.W_OK):
        return f"data dir {path} is not writable. {SERVER_DATA_HINT}"
    return None


@dataclass(frozen=True)
class SkewMeasurement:
    skew_ms: float          # local minus exchange, the minimum over the good samples
    used: int               # good samples
    samples: int            # samples attempted


async def measure_clock_skew(info_url: str = INFO_URL, coin: str = "BTC", *, samples: int = SKEW_SAMPLES,
                             min_ok: int = SKEW_MIN_OK, gap_s: float = SKEW_GAP_S, warmup: bool = True,
                             post: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
                             now: Callable[[], float] = time.time,
                             sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> SkewMeasurement:
    """Local clock minus exchange clock: the minimum over ``samples`` l2Book requests (specs/18 A).

    Each sample is local mid-round-trip minus the book's ``time``. That time is the last book update and is never
    in the future, so a single sample reads ahead by a few hundred ms even with a perfect clock (server probe
    2026-12-08: +176..+864 ms). The minimum is the estimate closest to the true offset (+121..+416 ms on the same
    server). One unmeasured warm-up request goes first, so no sample's round trip includes connection setup.
    Fewer than ``min_ok`` good samples raises (fail closed).

    Known limit: the residual lag (the minimum; +121..+416 ms on that server) still hides part of a clock running
    BEHIND the exchange: it is caught only beyond 500 ms + residual (~620-920 ms there). A clock 500 ms or more
    AHEAD always fails."""
    async def run(do_post: Callable[[dict[str, Any]], Awaitable[Any]]) -> SkewMeasurement:
        if warmup:
            try:
                await do_post({"type": "l2Book", "coin": coin})
            except Exception:  # noqa: BLE001 - the measured samples decide; a failed warm-up is not itself fatal
                pass
        skews: list[float] = []
        last_err: Exception | None = None
        for i in range(samples):
            if i or warmup:
                await sleep(gap_s)
            try:
                t0 = now()
                body = await do_post({"type": "l2Book", "coin": coin})
                t1 = now()
                exch_ms = float(body["time"])
            except Exception as exc:  # noqa: BLE001 - one bad sample is tolerated; too many fail closed below
                last_err = exc
                continue
            skews.append((t0 + t1) / 2 * 1000 - exch_ms)
        if len(skews) < min_ok:
            raise RuntimeError(f"clock skew: only {len(skews)}/{samples} samples succeeded (last error: {last_err!r})")
        return SkewMeasurement(min(skews), len(skews), samples)

    if post is not None:
        return await run(post)
    import httpx

    async with httpx.AsyncClient(timeout=5.0, verify=True) as client:
        async def http_post(payload: dict[str, Any]) -> Any:
            r = await client.post(info_url, json=payload)
            r.raise_for_status()
            return r.json()

        return await run(http_post)


async def measure_clock_skew_ms(**kwargs: Any) -> float:
    """``measure_clock_skew`` as a plain number, for ClockSkewMonitor."""
    return (await measure_clock_skew(**kwargs)).skew_ms


async def run_preflight(settings: Settings, *, jev_client: Any | None = None, network: bool = True) -> PreflightReport:
    checks: list[Check] = []
    # config invariants (validators raise on any L1–L8 violation)
    try:
        load_risk_limits(settings.root / "config" / "risk_limits.toml")
        checks.append(Check("config", True, "risk limits and strategy validate", critical=True))
    except ConfigError as exc:
        checks.append(Check("config", False, str(exc), critical=True))
    # kill switch
    ks = KillSwitch(settings.kill_switch_path)
    try:
        ks.check_armed()
        tripped = ks.is_tripped()
        checks.append(Check("kill_switch", not tripped,
                            f"TRIPPED: remove {ks.path} after review" if tripped else f"armed at {ks.path}",
                            critical=True))
    except KillSwitchError as exc:
        checks.append(Check("kill_switch", False, str(exc), critical=True))
    # data dir
    data = settings.data_dir
    problem = data_dir_problem(data)
    if problem is not None:
        checks.append(Check("data_dir", False, problem, critical=True))
    else:
        onedrive = "onedrive" in str(data.resolve()).lower()
        checks.append(Check("data_dir", not onedrive,
                            f"{data} is inside OneDrive: sync can lock SQLite/WAL files; prefer a local path"
                            if onedrive else str(data)))
    if network:
        tls = await tls_self_test([INFO_URL, JEV_URL])
        checks.append(Check("tls", all(tls.values()), ", ".join(f"{u}: {'ok' if v else 'FAILED'}"
                                                               for u, v in tls.items()), critical=False))
        try:
            m = await measure_clock_skew()
            skew = m.skew_ms
            ok = abs(skew) <= MAX_SKEW_MS
            checks.append(Check("clock_skew", ok, f"local - exchange = {skew:+.0f} ms (min of {m.used}/{m.samples} samples)"
                                + ("" if ok else " (> 500 ms: resync the system clock; trader runs DEGRADED "
                                                  "until the periodic check sees it fixed)")))
        except Exception as exc:  # noqa: BLE001
            checks.append(Check("clock_skew", False, f"could not measure: {exc!r}"))
    if jev_client is not None:
        baseline = await jev_client.calibrate_baseline()
        checks.append(Check("jev", baseline is not None,
                            f"auth ok, question-only baseline {baseline} tokens" if baseline is not None
                            else "Jev unreachable or unauthorised: every decision will be HOLD"))
    checks.append(Check("execution_mode", True, f"{settings.execution_mode.value} (live is unreachable in this build)",
                        critical=False))
    return PreflightReport(tuple(checks))
