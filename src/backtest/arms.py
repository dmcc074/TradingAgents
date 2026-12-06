"""Replay arms shared by ``python -m src.backtest`` and the Gate 4a edge report, so the two cannot drift apart."""

from __future__ import annotations

from pathlib import Path

from specs.schemas import MapperThresholds, ReflexConfig
from src.backtest.controls import RandomReflex
from src.common.clock import Clock
from src.reflex.cache import ResponseCache
from src.reflex.offline import cached_replay_reflex
from src.reflex.protocol import ReflexClient
from src.reflex.rule_baseline import RuleBaselineReflex

ARMS = ("random", "rule_baseline", "jev-cache")


def build_reflex(arm: str, clock: Clock, *, seed: int = 7, cache_path: Path | None = None) -> ReflexClient:
    """A fresh Reflex client for one replay run. ``jev-cache`` answers only from the cache (no network)."""
    if arm == "random":
        return RandomReflex(seed, clock)
    if arm == "rule_baseline":
        return RuleBaselineReflex(clock=clock)
    if arm == "jev-cache":
        if cache_path is None:
            raise ValueError("the jev-cache arm needs a cache path")
        return cached_replay_reflex(ResponseCache(cache_path), ReflexConfig(), MapperThresholds(), clock)
    raise ValueError(f"unknown arm {arm!r}; expected one of {ARMS}")
