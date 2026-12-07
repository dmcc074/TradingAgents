"""Daily aggregation of 5 m klines + cross-check vs Binance 1d (specs/11_r1_architecture_plan.md §1, T1)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from src.common.errors import DataIntegrityError
from tests.conftest import impl

UTC = timezone.utc
D1 = date(2024, 3, 1)
D2 = date(2024, 3, 2)
D3 = date(2024, 3, 3)


def _k(open_ts: datetime, o: float, h: float, lo: float, c: float, interval_s: int = 300):
    bh = impl("src.marketdata.binance_history")
    return bh.Kline(open_ts, open_ts + timedelta(seconds=interval_s), o, h, lo, c, 1.0, 0.5, 10)


def _day_5m(day: date, base: float, skip: frozenset[int] = frozenset()) -> list:
    """288 bars for a UTC day; bar i has open base+i, close base+i+0.5, high base+i+1, low base+i-1.
    Bar 100 carries the day's extreme high and bar 200 the extreme low."""
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    out = []
    for i in range(288):
        if i in skip:
            continue
        o = base + i
        h, lo = o + 1.0, o - 1.0
        if i == 100:
            h = base + 10_000.0
        if i == 200:
            lo = base - 500.0
        out.append(_k(start + timedelta(minutes=5 * i), o, h, lo, o + 0.5))
    return out


def _ref_daily(day: date, close: float):
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    return _k(start, close - 1.0, close + 5.0, close - 5.0, close, interval_s=86400)


# ----------------------------------------------------------------------------- aggregate_daily
def test_two_full_days_exact_ohlc_and_count() -> None:
    db = impl("src.backtest.daily_bars")
    bars = db.aggregate_daily(_day_5m(D1, 1000.0) + _day_5m(D2, 2000.0))
    assert [b.day for b in bars] == [D1, D2]
    b1, b2 = bars
    assert (b1.open, b1.high, b1.low, b1.close, b1.n_5m) == (1000.0, 11_000.0, 500.0, 1000.0 + 287.5, 288)
    assert (b2.open, b2.high, b2.low, b2.close, b2.n_5m) == (2000.0, 12_000.0, 1500.0, 2000.0 + 287.5, 288)


def test_day_with_missing_interior_bars_is_kept_and_counted() -> None:
    db = impl("src.backtest.daily_bars")
    skip = frozenset({100, 150, 151})                       # drops the bar carrying the day's high
    (b,) = db.aggregate_daily(_day_5m(D1, 1000.0, skip))
    assert b.n_5m == 285
    assert (b.open, b.close, b.low) == (1000.0, 1287.5, 500.0)
    assert b.high == 1000.0 + 287 + 1.0                    # max of the bars actually present


def test_day_missing_first_and_last_bars_uses_nearest_available() -> None:
    db = impl("src.backtest.daily_bars")
    (b,) = db.aggregate_daily(_day_5m(D1, 1000.0, frozenset({0, 1, 287})))
    assert b.n_5m == 285
    assert b.open == 1002.0                                 # first AVAILABLE bar's open
    assert b.close == 1000.0 + 286 + 0.5                    # last AVAILABLE bar's close


def test_whole_absent_day_between_present_days_raises() -> None:
    db = impl("src.backtest.daily_bars")
    with pytest.raises(DataIntegrityError):
        db.aggregate_daily(_day_5m(D1, 1000.0) + _day_5m(D3, 3000.0))


def test_unsorted_input_raises() -> None:
    db = impl("src.backtest.daily_bars")
    ks = _day_5m(D1, 1000.0)
    ks[10], ks[11] = ks[11], ks[10]
    with pytest.raises(DataIntegrityError):
        db.aggregate_daily(ks)


def test_duplicate_open_ts_raises() -> None:
    db = impl("src.backtest.daily_bars")
    ks = _day_5m(D1, 1000.0)
    ks.insert(11, ks[10])
    with pytest.raises(DataIntegrityError):
        db.aggregate_daily(ks)


def test_daily_bar_is_frozen() -> None:
    db = impl("src.backtest.daily_bars")
    (b,) = db.aggregate_daily(_day_5m(D1, 1000.0))
    with pytest.raises(Exception):
        b.close = 1.0  # type: ignore[misc]


# ----------------------------------------------------------------------------- cross_check
def _daily_and_ref():
    db = impl("src.backtest.daily_bars")
    daily = db.aggregate_daily(_day_5m(D1, 1000.0) + _day_5m(D2, 2000.0) + _day_5m(D3, 3000.0))
    ref = [_ref_daily(b.day, b.close) for b in daily]
    return db, daily, ref


def test_cross_check_identical_reference_is_zero() -> None:
    db, daily, ref = _daily_and_ref()
    cc = db.cross_check(daily, ref)
    assert (cc.max_rel, cc.p99_rel, cc.flagged, cc.n_compared, cc.missing_in_ref) == (0.0, 0.0, (), 3, 0)


def test_cross_check_flags_perturbed_day() -> None:
    db, daily, ref = _daily_and_ref()
    ref[1] = replace(ref[1], close=ref[1].close * 1.005)
    cc = db.cross_check(daily, ref)
    assert len(cc.flagged) == 1
    day, rel = cc.flagged[0]
    assert day == D2
    expected = abs(daily[1].close / ref[1].close - 1)
    assert rel == pytest.approx(expected) and rel == pytest.approx(0.005, rel=1e-2)
    assert cc.max_rel == pytest.approx(expected)
    assert 0.0 < cc.p99_rel <= cc.max_rel


def test_cross_check_threshold_is_ten_bp() -> None:
    db, daily, ref = _daily_and_ref()
    ref[0] = replace(ref[0], close=daily[0].close / 1.0009)   # 0.09 % → not flagged
    ref[2] = replace(ref[2], close=daily[2].close / 1.0011)   # 0.11 % → flagged
    cc = db.cross_check(daily, ref)
    assert [d for d, _ in cc.flagged] == [D3]


def test_cross_check_flagged_sorted_by_date() -> None:
    db, daily, ref = _daily_and_ref()
    ref = [replace(r, close=r.close * 1.01) for r in reversed(ref)]
    cc = db.cross_check(daily, ref)
    assert [d for d, _ in cc.flagged] == [D1, D2, D3]


def test_cross_check_one_sided_days_ignored_but_counted() -> None:
    db, daily, ref = _daily_and_ref()
    extra = _ref_daily(date(2024, 3, 10), 1.0)                 # ref-only day: ignored
    cc = db.cross_check(daily, [ref[0], ref[2], extra])        # D2 missing in ref
    assert cc.n_compared == 2
    assert cc.missing_in_ref == 1
    assert (cc.max_rel, cc.flagged) == (0.0, ())


def test_empty_input_raises() -> None:
    db = impl("src.backtest.daily_bars")
    with pytest.raises(DataIntegrityError):
        db.aggregate_daily([])


def test_cross_check_with_no_overlap_raises() -> None:
    db, daily, _ = _daily_and_ref()
    with pytest.raises(DataIntegrityError):
        db.cross_check(daily, [_ref_daily(date(2024, 3, 10), 1.0)])


# ----------------------------------------------------------------------------- outage patching (deviation from spec 11 §1, disclosed)
def test_aggregate_daily_lenient_leaves_gap_days_for_patching() -> None:
    from datetime import date, datetime, timedelta, timezone

    from src.marketdata.binance_history import Kline

    db = impl("src.backtest.daily_bars")
    t0 = datetime(2018, 2, 7, tzinfo=timezone.utc)

    def k(t):
        return Kline(t, t + timedelta(minutes=5), 1.0, 1.0, 1.0, 1.0, 1.0, 0.5, 1)

    ks = [k(t0 + timedelta(minutes=5 * i)) for i in range(288)]
    ks += [k(t0 + timedelta(days=2, minutes=5 * i)) for i in range(288)]
    bars, missing = db.aggregate_daily(ks, allow_missing_days=True)
    assert [b.day for b in bars] == [date(2018, 2, 7), date(2018, 2, 9)] and missing == [date(2018, 2, 8)]


def test_patch_from_reference_fills_missing_and_thin_days() -> None:
    from datetime import date, datetime, timedelta, timezone

    from src.marketdata.binance_history import Kline

    db = impl("src.backtest.daily_bars")
    d = [date(2018, 2, 7), date(2018, 2, 8), date(2018, 2, 10)]
    bars = [db.DailyBar(d[0], 1, 2, 0.5, 1.5, 288), db.DailyBar(d[1], 1, 1, 1, 1, 5), db.DailyBar(d[2], 3, 4, 2, 3, 288)]
    ref = [Kline(datetime(2018, 2, 7 + i, tzinfo=timezone.utc), datetime(2018, 2, 8 + i, tzinfo=timezone.utc),
                 10 + i, 20 + i, 5 + i, 15 + i, 1.0, 0.5, 1) for i in range(4)]
    out, patched = db.patch_from_reference(bars, ref, min_n=144)
    assert [b.day for b in out] == [date(2018, 2, 7) + timedelta(days=i) for i in range(4)]
    assert out[0] == bars[0] and out[3] == bars[2]                    # healthy days untouched
    assert (out[1].open, out[1].close, out[1].n_5m) == (11, 16, 0)     # thin day replaced by the reference
    assert (out[2].open, out[2].close, out[2].n_5m) == (12, 17, 0)     # missing day filled
    assert patched == [date(2018, 2, 8), date(2018, 2, 9)]


def test_patch_without_reference_raises() -> None:
    from datetime import date

    from src.common.errors import DataIntegrityError

    db = impl("src.backtest.daily_bars")
    bars = [db.DailyBar(date(2018, 2, 7), 1, 1, 1, 1, 288), db.DailyBar(date(2018, 2, 9), 1, 1, 1, 1, 288)]
    with pytest.raises(DataIntegrityError):
        db.patch_from_reference(bars, [], min_n=144)
