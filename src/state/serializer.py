"""Canonical snapshot serializer and the 360-token budget (L6)."""

from __future__ import annotations

import hashlib
import json

from specs.schemas import (  # re-exported constants
    CONSERVATIVE_CHARS_PER_TOKEN,
    MAX_STATE_CHARS,
    MAX_STATE_TOKENS,
    ModelSnapshot,
    estimate_state_tokens,
)
from src.common.errors import TokenBudgetExceeded

__all__ = ["CONSERVATIVE_CHARS_PER_TOKEN", "MAX_STATE_CHARS", "MAX_STATE_TOKENS", "estimate_tokens", "serialize",
           "snapshot_id"]


def serialize(snap: ModelSnapshot) -> str:
    """Compact JSON in schema field order. Raises TokenBudgetExceeded instead of ever returning > 504 chars."""
    out = json.dumps(snap.model_dump(mode="json"), separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    if len(out) > MAX_STATE_CHARS or estimate_state_tokens(len(out)) > MAX_STATE_TOKENS:
        raise TokenBudgetExceeded(f"serialized snapshot is {len(out)} chars (> {MAX_STATE_CHARS})")
    return out


def estimate_tokens(serialized: str) -> int:
    return estimate_state_tokens(len(serialized))


def snapshot_id(serialized: str) -> str:
    return hashlib.sha256(serialized.encode("ascii")).hexdigest()
