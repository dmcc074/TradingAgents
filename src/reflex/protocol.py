"""Reflex boundary (02 §5.5). Every implementation MUST NOT raise: failures become the canonical HOLD."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from specs.schemas import ReflexDecision, SnapshotEnvelope


@runtime_checkable
class ReflexClient(Protocol):
    async def decide(self, env: SnapshotEnvelope) -> ReflexDecision: ...
