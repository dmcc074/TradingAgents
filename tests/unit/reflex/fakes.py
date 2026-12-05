"""Test doubles for the Jev SDK. Responses are real `typesafe_sdk.SystemOneResponse` objects."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any, Callable

from typesafe_sdk import SystemOneResponse

QUESTION_BASELINE_TOKENS = 650      # measured live: 5 questions + near-empty state


def make_response(
    direction: dict[str, float],
    *,
    regime: dict[str, float] | None = None,
    toxic: float = 0.10,
    setup: tuple[float, float, float, float] = (0.05, 0.15, 0.65, 0.15),
    risk: dict[str, float] | None = None,
    input_tokens: int = QUESTION_BASELINE_TOKENS + 320,
) -> SystemOneResponse:
    n = len(direction)
    pmax = max(direction.values())
    conf = round(max(0.0, (pmax - 1 / n) / (1 - 1 / n)), 2)
    return SystemOneResponse.model_validate({
        "model": "jev-1.14.0",
        "usage": {"input_tokens": input_tokens, "output_tokens": 160},
        "answers": {
            "regime": {"type": "choice", "choice": max(regime or {"trending": 1}, key=(regime or {"trending": 1}).get),
                       "confidence": 0.5,
                       "probabilities": regime or {"trending": 0.8, "mean_reverting": 0.1, "high_vol": 0.1, "crisis": 0.0}},
            "direction": {"type": "choice", "choice": max(direction, key=direction.get), "confidence": conf,
                          "probabilities": direction},
            "toxic_flow": {"type": "noul", "noul": toxic},
            "setup_quality": {"type": "score", "score": sum(i * p for i, p in enumerate(setup)), "confidence": 0.5,
                              "legend": {0: "none", 1: "weak", 2: "valid", 3: "strong"},
                              "probabilities": {i: p for i, p in enumerate(setup)}},
            "risk_state": {"type": "choice", "choice": "safe", "confidence": 0.5,
                           "probabilities": risk or {"safe": 0.85, "caution": 0.10, "danger": 0.05}},
        },
    })


@dataclass
class FakeTypeSafe:
    """Scripted async stand-in for `AsyncTypeSafeClient.system_one`.

    `script(call_index) -> (delay_s, response) | BaseException`. Near-empty states (baseline calibration)
    always return QUESTION_BASELINE_TOKENS immediately.
    """

    script: Callable[[int], Any]
    calls: list[dict[str, Any]] = field(default_factory=list)
    in_flight: int = 0
    max_in_flight: int = 0

    async def system_one(self, state: Any, questions: Any, *, model: str | None = None, retry: Any = None,
                         timeout: Any = None, **kwargs: Any) -> SystemOneResponse:
        if len(json.dumps(state)) < 40:
            return make_response({"long": 0.34, "short": 0.33, "flat": 0.33}, input_tokens=QUESTION_BASELINE_TOKENS)
        idx = len(self.calls)
        self.calls.append({"state": state, "questions": questions, "model": model, "retry": retry})
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            behaviour = self.script(idx)
            if isinstance(behaviour, BaseException):
                raise behaviour
            delay, response = behaviour
            await asyncio.sleep(delay)
            return response
        finally:
            self.in_flight -= 1
