"""W0 vectorised first passage == the reference labeler (specs/06_w0_implementation_plan.md T4).

The numpy speed path must reproduce ``label_bracket`` exactly (exit reason, exit price, bars used) for every entry,
including same-bar double hits (→ stop), exact barrier touches and windows that run off the end of the data.
Entry is the OPEN of bar T+1 for a decision at the close of bar T (no own-close leak).
"""

from __future__ import annotations

from datetime import timedelta

import numpy as np
import pytest

from specs.schemas import Direction
from tests.conftest import T0, impl

STOPS, RATIOS, HORIZONS = (0.005, 0.02), (1.5, 3.0), (12, 48)


def _bars(n: int = 3000, seed: int = 3):
    t = impl("src.state.types")
    rng = np.random.default_rng(seed)
    close = 100.0 * np.exp(np.cumsum(rng.normal(0, 0.003, n)))
    opens = np.concatenate([[100.0], close[:-1]])
    wick = np.abs(rng.normal(0, 0.002, n))
    high = np.maximum(opens, close) * (1 + wick)
    low = np.minimum(opens, close) * (1 - wick)
    for i in rng.choice(np.arange(5, n), 40, replace=False):          # huge bars → same-bar double hits
        high[i], low[i] = max(opens[i], close[i]) * 1.05, min(opens[i], close[i]) * 0.95
    for e in rng.choice(np.arange(1, n - 10), 40, replace=False):     # exact touches of a 50 bp stop / TP
        j = e + 2
        if rng.random() < 0.5:
            low[j] = opens[e] * (1 - 0.005)
            high[j] = max(high[j], opens[j], close[j])
        else:
            high[j] = opens[e] * (1 + 0.005 * 1.5)
            low[j] = min(low[j], opens[j], close[j])
        low[j], high[j] = min(low[j], opens[j], close[j]), max(high[j], opens[j], close[j])
    bars = []
    for i in range(n):
        ts = T0 + timedelta(minutes=5 * i)
        bars.append(t.Bar("BTC", 300, ts, ts + timedelta(minutes=5), float(opens[i]), float(high[i]),
                          float(low[i]), float(close[i]), 1.0, 0.5, 1, 0, ts + timedelta(minutes=5),
                          ts + timedelta(minutes=5)))
    return bars


@pytest.fixture(scope="module")
def bars():
    return _bars()


@pytest.mark.parametrize("side", [Direction.LONG, Direction.SHORT])
@pytest.mark.parametrize("stop", STOPS)
@pytest.mark.parametrize("ratio", RATIOS)
def test_fast_path_equals_reference(bars, side: Direction, stop: float, ratio: float) -> None:
    sg, lab = impl("src.backtest.structure_grid"), impl("src.backtest.bracket_labeler")
    arr = sg.BarArrays.from_bars(bars)
    entries = np.arange(1, len(bars))
    hits = sg.first_hits(arr, entries, long=side is Direction.LONG, stop_frac=stop, tp_frac=stop * ratio,
                         max_h=max(HORIZONS))
    seen: set[str] = set()
    for h in HORIZONS:
        reason, exit_px, used = sg.classify(arr, entries, hits, h)
        seen |= {sg.REASONS[r] for r in set(reason.tolist())}
        same_bar = (hits.stop_k == hits.tp_k) & (hits.stop_k < h)
        assert same_bar.any(), "fixture must contain same-bar double hits"
        for k, e in enumerate(entries):
            ref = lab.label_bracket(side=side, entry_px=bars[e].open, stop_frac=stop, tp_frac=stop * ratio,
                                    horizon_bars=h, future_bars=bars[e:], cost_frac=0.0)
            assert sg.REASONS[reason[k]] == ref.exit_reason, (e, h)
            assert int(used[k]) == ref.bars_used, (e, h)
            if ref.exit_px is None:
                assert np.isnan(exit_px[k])
            else:
                assert exit_px[k] == ref.exit_px, (e, h)          # exact: same float formula
    assert seen == {"tp", "stop", "time", "incomplete"}, seen


def test_entry_is_next_open(bars) -> None:
    sg = impl("src.backtest.structure_grid")
    arr = sg.BarArrays.from_bars(bars)
    e = np.array([100])
    base = sg.classify(arr, e, sg.first_hits(arr, e, long=True, stop_frac=0.005, tp_frac=0.01, max_h=12), 12)
    moved_close = sg.BarArrays.from_bars(bars)
    moved_close.c[99] *= 1.5                                        # decision bar T's close: irrelevant to the trade
    alt = sg.classify(moved_close, e, sg.first_hits(moved_close, e, long=True, stop_frac=0.005, tp_frac=0.01,
                                                    max_h=12), 12)
    assert [x.tolist() for x in base] == [x.tolist() for x in alt]
    assert sg.entry_prices(arr, e)[0] == bars[100].open


def test_gap_windows_dropped() -> None:
    sg = impl("src.backtest.structure_grid")
    bs = _bars(200, seed=5)
    bs = bs[:50] + bs[53:]                                          # 3 missing bars after index 49
    arr = sg.BarArrays.from_bars(bs)
    ok = sg.valid_entries(arr, np.arange(1, len(bs)), horizon=12)
    # decision bar T = e-1 and the window [e, e+11] must be contiguous; a window crossing index 50 is invalid
    for e in range(1, len(bs)):
        crosses = (e - 1) < 50 <= (e + 11)
        fits = e + 12 <= len(bs)
        assert ok[e - 1] == (fits and not crosses), e
