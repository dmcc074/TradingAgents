"""Offline Reflex adapters (no network):

- ``DeterministicMockClient``: a stand-in for ``AsyncTypeSafeClient`` that returns real ``SystemOneResponse``
  objects derived deterministically from the state and call order. Plugged into ``JevReflex`` it exercises the
  full production path (ensemble, mapper, budget check, cache) offline.
- ``cached_replay_reflex``: a ``JevReflex`` that answers only from the response cache. Samples recorded live are
  replayed exactly; anything missing yields the canonical HOLD. No API calls are possible.
"""

from __future__ import annotations

import hashlib
import json
import random
from collections import defaultdict
from typing import Any

from specs.schemas import MapperThresholds, ReflexConfig
from src.common.clock import Clock
from src.common.metrics import Metrics
from src.reflex.cache import ResponseCache
from src.reflex.jev_client import JevReflex

QUESTION_TOKENS = 650   # measured question-only baseline (02 §1.1); used by the mock for realistic usage


def _round_probs(p: list[float]) -> list[float]:
    r = [round(x, 2) for x in p]
    r[r.index(max(r))] = round(r[r.index(max(r))] + (1.0 - sum(r)), 2)
    return r


class DeterministicMockClient:
    """Deterministic, network-free ``system_one``. Momentum-flavoured so replays produce varied decisions."""

    def __init__(self, seed: int = 0, noise: float = 0.03) -> None:
        self.seed = seed
        self.noise = noise
        self._calls: dict[str, int] = defaultdict(int)

    async def system_one(self, state: Any, questions: Any, *, model: str | None = None, retry: Any = None,
                         timeout: Any = None, **_: Any) -> Any:
        from typesafe_sdk import SystemOneResponse

        text = json.dumps(state, sort_keys=True)
        h = hashlib.sha256(f"{self.seed}|{text}".encode()).hexdigest()
        n = self._calls[h]
        self._calls[h] += 1
        rng = random.Random(f"{h}|{n}")
        px = state.get("px", {}) if isinstance(state, dict) else {}
        mom = max(-1.0, min(1.0, (px.get("r_1h_bp", 0) + 0.5 * px.get("r_4h_bp", 0)) / 150.0))
        lo, sh = 0.2 + 0.6 * max(mom, 0), 0.2 + 0.6 * max(-mom, 0)
        fl = 1.0
        raw = [lo + rng.uniform(-self.noise, self.noise), sh + rng.uniform(-self.noise, self.noise),
               fl + rng.uniform(-self.noise, self.noise)]
        tot = sum(raw)
        d = _round_probs([x / tot for x in raw])
        conf = round(max(0.0, (max(d) - 1 / 3) / (2 / 3)), 2)
        reg = _round_probs([0.55, 0.25, 0.15, 0.05])
        compact = json.dumps(state, separators=(",", ":"))
        tokens = QUESTION_TOKENS + (len(compact) * 5 + 6) // 7 if len(compact) > 40 else QUESTION_TOKENS
        return SystemOneResponse.model_validate({
            "model": model or "jev-mock",
            "usage": {"input_tokens": tokens, "output_tokens": 160},
            "answers": {
                "regime": {"type": "choice", "choice": "trending", "confidence": 0.3,
                           "probabilities": dict(zip(["trending", "mean_reverting", "high_vol", "crisis"], reg))},
                "direction": {"type": "choice", "choice": ["long", "short", "flat"][d.index(max(d))],
                              "confidence": conf, "probabilities": dict(zip(["long", "short", "flat"], d))},
                "toxic_flow": {"type": "noul", "noul": round(rng.uniform(0.05, 0.25), 2)},
                "setup_quality": {"type": "score", "score": 1.9, "confidence": 0.4,
                                  "legend": {0: "none", 1: "weak", 2: "valid", 3: "strong"},
                                  "probabilities": {0: 0.05, 1: 0.15, 2: 0.6, 3: 0.2}},
                "risk_state": {"type": "choice", "choice": "safe", "confidence": 0.6,
                               "probabilities": {"safe": 0.8, "caution": 0.15, "danger": 0.05}},
            },
        })


class _NoNetwork:
    async def system_one(self, *args: Any, **kwargs: Any) -> Any:
        raise ConnectionError("offline replay: Jev is not reachable by design")


def cached_replay_reflex(cache: ResponseCache, cfg: ReflexConfig, th: MapperThresholds, clock: Clock,
                         metrics: Metrics | None = None) -> JevReflex:
    return JevReflex(_NoNetwork(), cfg, th, cache, clock, metrics or Metrics())
