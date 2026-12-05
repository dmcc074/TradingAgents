"""Preflight (02 §5.8): TLS, clock skew vs. the exchange, config invariants, kill switch armed, data dir, Jev auth.

Paper mode turns most failures into warnings (the process still starts, possibly DEGRADED); live would REFUSE,
but live is unreachable in this build anyway.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from typesafe_sdk.constants import DEFAULT_BASE_URL as JEV_URL

from src.common.config import Settings
from src.common.errors import ConfigError, KillSwitchError
from src.common.tls import tls_self_test
from src.risk.kill_switch import KillSwitch
from src.risk.limits import load_risk_limits

INFO_URL = "https://api.hyperliquid.xyz/info"
MAX_SKEW_MS = 500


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


async def measure_clock_skew_ms(info_url: str = INFO_URL, coin: str = "BTC") -> float:
    """Local clock minus exchange clock (ms), using the l2Book 'time' and half the round trip."""
    import httpx

    async with httpx.AsyncClient(timeout=5.0, verify=True) as client:
        t0 = time.time()
        r = await client.post(info_url, json={"type": "l2Book", "coin": coin})
        t1 = time.time()
        r.raise_for_status()
        exch_ms = float(r.json()["time"])
    local_mid_ms = (t0 + t1) / 2 * 1000
    return local_mid_ms - exch_ms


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
    try:
        data.mkdir(parents=True, exist_ok=True)
        onedrive = "onedrive" in str(data.resolve()).lower()
        checks.append(Check("data_dir", not onedrive,
                            f"{data} is inside OneDrive: sync can lock SQLite/WAL files; prefer a local path"
                            if onedrive else str(data)))
    except OSError as exc:
        checks.append(Check("data_dir", False, str(exc), critical=True))
    if network:
        tls = await tls_self_test([INFO_URL, JEV_URL])
        checks.append(Check("tls", all(tls.values()), ", ".join(f"{u}: {'ok' if v else 'FAILED'}"
                                                               for u, v in tls.items()), critical=False))
        try:
            skew = await measure_clock_skew_ms()
            ok = abs(skew) <= MAX_SKEW_MS
            checks.append(Check("clock_skew", ok, f"local - exchange = {skew:+.0f} ms"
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
