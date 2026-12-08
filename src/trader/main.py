"""Composition root of the paper trader (02 §5.8): the only place concrete adapters are wired together.

Strictly paper: the execution adapter is always PaperExchange. EXECUTION_MODE=live is refused (no live adapter
exists until the operator selects a venue; live_guard always fails), so the process never reaches LIVE_RUNNING.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any, Mapping

from specs.schemas import QUESTION_SET_VERSION, ExecutionMode, MapperThresholds, Mode, ReflexConfig, WakeupConfig
from src.common.clock import LiveClock
from src.common.config import Settings, load_toml, read_dotenv
from src.common.errors import ConfigError
from src.common.journal import Journal
from src.common.metrics import Metrics
from src.common.tls import install_system_trust
from src.execution.costs import CostModel, load_cost_profiles
from src.execution.mode import ModeController, live_guard
from src.execution.order_manager import OrderManager
from src.execution.paper import PaperExchange
from src.execution.portfolio import Portfolio
from src.marketdata.hyperliquid_public import HyperliquidPublicFeed
from src.reflex.cache import ResponseCache
from src.reflex.jev_client import JevReflex
from src.risk.calibration import Calibrator
from src.risk.circuit_breakers import CooldownTracker, DailyLossMonitor, DrawdownMonitor
from src.risk.engine import RiskEngine
from src.risk.kill_switch import KillSwitch
from src.risk.limits import load_risk_limits
from src.state.wakeup import WakeupFilter
from src.trader.loop import DecisionPipeline
from src.trader.clock_monitor import ClockSkewMonitor
from src.trader.preflight import apply_preflight_warnings, data_dir_problem, measure_clock_skew_ms, run_preflight
from src.trader.state_store import StateRestoreError, apply_restored_modes, load_and_restore

log = logging.getLogger("ta.trader")
BACKOFF_S = (1, 2, 5, 10, 30)


def _jev_client(env: Mapping[str, str], cfg: ReflexConfig) -> Any:
    from typesafe_sdk import AsyncTypeSafeClient, RetryPolicy

    key = env.get("TYPESAFE_API_KEY", "")
    if not key:
        raise ConfigError("TYPESAFE_API_KEY is not set (.env or environment)")
    return AsyncTypeSafeClient(api_key=key, model=cfg.model_id,
                               retry=RetryPolicy(max_retries=0, timeout=cfg.per_call_timeout_s),
                               timeout=cfg.per_call_timeout_s)


async def run_trader(settings: Settings, stop: asyncio.Event, *, env: Mapping[str, str] | None = None) -> int:
    if settings.execution_mode is not ExecutionMode.PAPER:
        ks = KillSwitch(settings.kill_switch_path)
        res = live_guard(settings, ks, Calibrator(None), reconciled=False, tls_ok=False)
        log.critical("live trading refused: %s", "; ".join(res.reasons))
        return 3
    install_system_trust()
    env = dict(env if env is not None else {**read_dotenv(settings.root / ".env"), **os.environ})
    root = settings.root
    trader_cfg = load_toml(root / "config" / "trader.toml").get("trader", {})
    symbols = list(trader_cfg.get("symbols", ["BTC", "ETH"]))
    equity0 = float(trader_cfg.get("starting_equity", 10_000.0))
    reflex_toml = load_toml(root / "config" / "reflex.toml")
    rcfg = ReflexConfig(**reflex_toml.get("reflex", {}))
    th = MapperThresholds(**reflex_toml.get("mapper", {}))
    wcfg = WakeupConfig(**load_toml(root / "config" / "wakeup.toml").get("wakeup", {}))
    limits = load_risk_limits(root / "config" / "risk_limits.toml")
    profile = load_cost_profiles(root / "config" / "cost_profiles.toml")[settings.strategy.cost_profile]
    clock = LiveClock()
    metrics = Metrics()
    data = settings.data_dir
    problem = data_dir_problem(data)
    if problem is not None:              # specs/18 B: REFUSED (exit 2, OnFailure alert), not an OSError traceback
        log.critical("refusing to start: %s", problem)
        return 2
    journal = Journal(data / "journal.sqlite3")
    await journal.start()
    mode = ModeController(ExecutionMode.PAPER, journal, clock)
    mode.transition(Mode.PREFLIGHT, "boot")
    client = _jev_client(env, rcfg)
    cache = ResponseCache(data / "jev_cache.sqlite3")
    reflex = JevReflex(client, rcfg, th, cache, clock, metrics)
    report = await run_preflight(settings, jev_client=reflex)
    for c in report.checks:
        (log.info if c.ok else log.warning)("preflight %-14s %s %s", c.name, "ok " if c.ok else "FAIL", c.detail)
    if not report.ok:
        mode.transition(Mode.REFUSED, "critical preflight failure")
        await client.aclose()
        cache.close()
        await journal.close()
        return 2
    kill_switch = KillSwitch(settings.kill_switch_path)
    costs = CostModel(profile)
    calibrator = Calibrator.load(root / "config" / "calibration.json")
    try:
        calibrator.assert_matches(rcfg.model_id, QUESTION_SET_VERSION)
    except ConfigError as exc:
        log.critical("refusing to start: %s", exc)
        mode.transition(Mode.REFUSED, f"calibration: {exc}")
        await client.aclose()
        cache.close()
        await journal.close()
        return 2
    risk = RiskEngine(limits, settings.strategy, settings, calibrator, kill_switch, costs,
                      DrawdownMonitor(limits, equity0), DailyLossMonitor(limits), CooldownTracker(limits), clock)
    exchange = PaperExchange(costs, clock, shorts_allowed=settings.strategy.shorts_allowed, starting_equity=equity0)
    pipeline = DecisionPipeline(
        symbols=symbols, reflex=reflex, risk=risk,
        orders=OrderManager(exchange, journal, clock, live_guard=None, stop_deadline_s=limits.stop_deadline_s),
        exchange=exchange, portfolio=Portfolio(equity0, exit_cost_frac=costs.exit_cost_frac), journal=journal, mode=mode, clock=clock,
        wakeup=WakeupFilter(wcfg), strategy=settings.strategy, kill_switch=kill_switch, metrics=metrics,
        persist_state=True)
    try:
        restored = await load_and_restore(pipeline)               # ladder + paper account survive restarts
    except StateRestoreError as exc:
        log.critical("refusing to start: %s", exc)
        mode.transition(Mode.REFUSED, f"restart state: {exc}")
        await client.aclose()
        cache.close()
        await journal.close()
        return 2
    for note in restored.notes if restored else ("no saved state: fresh paper account",):
        log.info("%s", note)
    mode.transition(Mode.PAPER_RUNNING, "preflight ok" + (" (with warnings)" if report.degraded else ""))
    apply_preflight_warnings(pipeline, report)
    apply_restored_modes(pipeline, restored)

    async def heartbeat() -> None:
        while not stop.is_set():
            await asyncio.sleep(1.0)
            await pipeline.check_kill_switch()
            if mode.mode is Mode.HALTED:
                stop.set()                                   # wake the feed loop so the process exits (code 1)
                return
            await pipeline.on_clock(clock.now())
            await metrics.flush(journal, clock.now())

    hb = asyncio.create_task(heartbeat())
    clock_mon = ClockSkewMonitor(measure_clock_skew_ms, pipeline)
    # preflight just measured: re-check soon if it was bad, else on the normal 10-minute cadence
    first = clock_mon.retry_s if "clock" in pipeline.degraded_reasons else clock_mon.interval_s
    cm = asyncio.create_task(clock_mon.run(stop, first_delay_s=first))
    attempt = 0
    try:
        while not stop.is_set() and mode.mode is not Mode.HALTED:
            feed = HyperliquidPublicFeed(symbols, clock=clock)
            try:
                async for ev in feed.stream():
                    attempt = 0
                    await pipeline.on_event(ev)
                    if stop.is_set() or mode.mode is Mode.HALTED:
                        break
            except (ConnectionError, OSError, TimeoutError) as exc:
                log.warning("feed error: %r", exc)
            if stop.is_set() or mode.mode is Mode.HALTED:
                break
            delay = BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)]
            attempt += 1
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
    finally:
        hb.cancel()
        cm.cancel()
        await asyncio.gather(hb, cm, return_exceptions=True)
        try:
            pipeline.persist()                                   # final save on clean shutdown
        except Exception:  # noqa: BLE001 - never mask the original exit path
            log.exception("final state save failed")
        await client.aclose()
        cache.close()
        await journal.close()
    return 1 if mode.mode is Mode.HALTED else 0


def run(env: Mapping[str, str], root: Path) -> int:
    from src.common.config import load_settings

    settings = load_settings(env, root)
    stop = asyncio.Event()

    async def _main() -> int:
        import signal

        loop = asyncio.get_running_loop()
        for sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None)):
            if sig is not None:
                try:
                    loop.add_signal_handler(sig, stop.set)
                except (NotImplementedError, RuntimeError):     # Windows: Ctrl+C raises KeyboardInterrupt instead
                    pass
        return await run_trader(settings, stop, env=env)

    try:
        return asyncio.run(_main())
    except KeyboardInterrupt:
        return 0
