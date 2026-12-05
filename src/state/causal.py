"""Causal guard (spec 01 §4.3): no feature may come from after the decision time, and none may be stale."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Mapping

from specs.schemas import max_staleness
from src.common.errors import CausalityViolation, SnapshotInvalid
from src.state.types import FeatureSet

DEFAULT_MAX_AGE: dict[str, timedelta] = {g: max_staleness(g) for g in ("book", "depth", "trades", "ctx")}


def feature_group(name: str) -> str:
    return re.split(r"[.:]", name, maxsplit=1)[0]


class CausalGuard:
    def __init__(self, max_age: Mapping[str, timedelta] | None = None) -> None:
        self.max_age = dict(DEFAULT_MAX_AGE if max_age is None else max_age)

    def check(self, fs: FeatureSet, *, built_ts: datetime) -> None:
        for name, fv in fs.values.items():
            if fv.event_ts > fs.as_of_ts:
                raise CausalityViolation(f"{name}: event_ts {fv.event_ts} > as_of_ts {fs.as_of_ts}")
            if fv.recv_ts > built_ts:
                raise CausalityViolation(f"{name}: recv_ts {fv.recv_ts} > built_ts {built_ts}")
        for name, fv in fs.values.items():
            limit = self.max_age.get(feature_group(name))
            if limit is not None and fs.as_of_ts - fv.event_ts > limit:
                raise SnapshotInvalid(f"{name}: stale by {fs.as_of_ts - fv.event_ts} (> {limit})")
