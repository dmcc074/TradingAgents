"""Offline paper replay over recorded events (02 §5.8): the SAME DecisionPipeline as the live paper trader.

Deterministic: ReplayClock driven by recv_ts, seeded/cached Reflex, deterministic ids → identical journal digest
on re-run. The control arms (rule_baseline, random_control) are admitted by gate G2 here, never in LIVE.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from specs.schemas import (
    CostScenario,
    ExecutionMode,
    FillRecord,
    Mode,
    RiskLimits,
    StrategyConfig,
    WakeupConfig,
)
from src.common.clock import ReplayClock
from src.common.config import Settings
from src.common.journal import Journal
from src.common.metrics import Metrics
from src.execution.costs import CostModel
from src.execution.mode import ModeController
from src.execution.order_manager import OrderManager
from src.execution.paper import PaperExchange
from src.execution.portfolio import Portfolio
from src.marketdata.event_store import read_events
from src.marketdata.replay_feed import ReplayFeed
from src.reflex.protocol import ReflexClient
from src.risk.calibration import Calibrator
from src.risk.circuit_breakers import CooldownTracker, DailyLossMonitor, DrawdownMonitor
from src.risk.engine import RiskEngine
from src.risk.kill_switch import KillSwitch
from src.state.features import FeatureConfig
from src.state.wakeup import WakeupFilter
from src.trader.loop import DecisionPipeline, SnapshotSummary, TradeRecord

UTC = timezone.utc
REPLAY_SOURCES = frozenset({"jev", "rule_baseline", "random_control"})
_DIGEST_TABLES = (("envelopes", "snapshot_id"), ("wake_decisions", "symbol, as_of_ts"),
                  ("decisions", "decision_id"), ("gate_results", "decision_id"), ("orders", "client_order_id"),
                  ("fills", "fill_id"), ("outcomes", "decision_id"),
                  ("mode_transitions", "id"), ("ladder_events", "id"))


@dataclass(frozen=True)
class ReplayResult:
    trades: tuple[TradeRecord, ...]
    fills: tuple[FillRecord, ...]
    snapshots: tuple[SnapshotSummary, ...]
    causality_violations: int
    invalid_snapshots: int
    decisions: int
    final_equity: float
    journal_digest: str
    journal_path: Path


def journal_digest(j: Journal) -> str:
    h = hashlib.sha256()
    for table, order in _DIGEST_TABLES:
        for row in j.rows(f"SELECT * FROM {table} ORDER BY {order}"):   # table names are constants above
            h.update(repr(row).encode())
    return h.hexdigest()


def _symbols(files: Sequence[Path]) -> list[str]:
    return sorted({ev.symbol for ev in read_events(files) if ev.channel != "gap"})


async def run_replay(files: Sequence[Path], reflex: ReflexClient, *, profile: CostScenario, strategy: StrategyConfig,
                     limits: RiskLimits, journal_path: Path, starting_equity: float = 10_000.0,
                     wakeup_cfg: WakeupConfig | None = None, feature_cfg: FeatureConfig | None = None,
                     calibrator: Calibrator | None = None, symbols: Sequence[str] | None = None) -> ReplayResult:
    files = list(files)
    journal_path = Path(journal_path)
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    if journal_path.exists():
        raise FileExistsError(f"replay journal already exists: {journal_path}")
    clock = ReplayClock(datetime(2000, 1, 1, tzinfo=UTC))
    journal = Journal(journal_path)
    await journal.start()
    try:
        root = journal_path.parent
        settings = Settings(execution_mode=ExecutionMode.PAPER, live_trading_confirmed=False,
                            allow_short_perps=strategy.allow_short_perps,
                            kill_switch_path=(root / f"{journal_path.stem}.KILL_SWITCH").resolve(),
                            data_dir=root, strategy=strategy, root=root)
        costs = CostModel(profile)
        kill_switch = KillSwitch(settings.kill_switch_path)
        risk = RiskEngine(limits, strategy, settings, calibrator or Calibrator(None), kill_switch, costs,
                          DrawdownMonitor(limits, starting_equity), DailyLossMonitor(limits),
                          CooldownTracker(limits), clock, allowed_sources=REPLAY_SOURCES)
        exchange = PaperExchange(costs, clock, shorts_allowed=strategy.shorts_allowed,
                                 starting_equity=starting_equity)
        mode = ModeController(ExecutionMode.PAPER, journal, clock)
        pipeline = DecisionPipeline(
            symbols=list(symbols) if symbols else _symbols(files), reflex=reflex, risk=risk,
            orders=OrderManager(exchange, journal, clock, live_guard=None, stop_deadline_s=limits.stop_deadline_s),
            exchange=exchange, portfolio=Portfolio(starting_equity, exit_cost_frac=costs.exit_cost_frac), journal=journal, mode=mode, clock=clock,
            wakeup=WakeupFilter(wakeup_cfg or WakeupConfig()), strategy=strategy, kill_switch=kill_switch,
            metrics=Metrics(), feature_cfg=feature_cfg)
        first = True
        async for ev in ReplayFeed(files, clock).stream():
            if first:
                mode.transition(Mode.PREFLIGHT, "replay start")
                mode.transition(Mode.PAPER_RUNNING, "replay")
                first = False
            await pipeline.on_event(ev)
        await pipeline.orders.flatten_all("end of replay")
        await pipeline._sync_fills()
        fills = tuple(FillRecord.model_validate_json(r[0]) for r in journal.rows("SELECT json FROM fills ORDER BY fill_id"))
        decisions = journal.rows("SELECT COUNT(*) FROM decisions")[0][0]
        pipeline.portfolio.mark(pipeline._marks(), clock.now())
        return ReplayResult(trades=tuple(pipeline.trades), fills=fills, snapshots=tuple(pipeline.snapshots),
                            causality_violations=pipeline.causality_violations,
                            invalid_snapshots=pipeline.invalid_snapshots, decisions=int(decisions),
                            final_equity=pipeline.portfolio.view().equity, journal_digest=journal_digest(journal),
                            journal_path=journal_path)
    finally:
        await journal.close()
