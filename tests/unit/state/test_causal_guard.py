"""RED: causal timestamp guard (spec 01 §4.3 rules 2, 8; 02 §5.4 causal.py)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from tests.conftest import T0, impl


def _fs(event_offsets: dict[str, timedelta], recv_lag: timedelta = timedelta(milliseconds=100)):
    types = impl("src.state.types")
    values = {
        name: types.FeatureValue(name=name, value=1.0, event_ts=T0 + off, recv_ts=T0 + off + recv_lag)
        for name, off in event_offsets.items()
    }
    return types.FeatureSet(symbol="BTC", as_of_ts=T0, values=values)


def _guard():
    causal = impl("src.state.causal")
    return causal.CausalGuard(max_age={"book": timedelta(seconds=5), "trades": timedelta(seconds=5),
                                       "ctx": timedelta(seconds=120)})


def test_accepts_features_at_or_before_as_of() -> None:
    fs = _fs({"book": timedelta(milliseconds=-300), "trades": timedelta(0), "ctx": timedelta(seconds=-60)})
    _guard().check(fs, built_ts=T0 + timedelta(seconds=1))


@pytest.mark.parametrize("feature", ["book", "trades", "ctx"])
def test_rejects_any_feature_from_the_future(feature: str) -> None:
    errors = impl("src.common.errors")
    offsets = {"book": timedelta(seconds=-1), "trades": timedelta(seconds=-1), "ctx": timedelta(seconds=-1)}
    offsets[feature] = timedelta(microseconds=1)
    with pytest.raises(errors.CausalityViolation):
        _guard().check(_fs(offsets), built_ts=T0 + timedelta(seconds=1))


def test_rejects_feature_received_after_build() -> None:
    errors = impl("src.common.errors")
    fs = _fs({"book": timedelta(seconds=-1)}, recv_lag=timedelta(seconds=3))   # recv at T0+2s
    with pytest.raises(errors.CausalityViolation):
        _guard().check(fs, built_ts=T0 + timedelta(seconds=1))


@pytest.mark.parametrize(
    ("group", "age", "stale"),
    [("book", 4.9, False), ("book", 5.1, True), ("trades", 5.1, True), ("ctx", 119.0, False), ("ctx", 121.0, True)],
)
def test_staleness_limits(group: str, age: float, stale: bool) -> None:
    errors = impl("src.common.errors")
    fs = _fs({group: -timedelta(seconds=age)})
    if stale:
        with pytest.raises(errors.SnapshotInvalid):
            _guard().check(fs, built_ts=T0 + timedelta(milliseconds=500))
    else:
        _guard().check(fs, built_ts=T0 + timedelta(milliseconds=500))
