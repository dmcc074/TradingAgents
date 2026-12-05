"""Feature math (pure) and the causal FeatureEngine (spec 01 §4.1, 02 §5.4).

Warm-up policy (Phase 4 decision, documented in 03/Gate 4): a snapshot needs ``min_warmup_bars`` closed
5 m bars (default 49 → r_4h is computable) and ``min_1m_bars`` 1 m bars. Longer look-back windows
(VWAP 24 h, z-scores 288 bars, depth 7 d, range 30 d, funding 7 d, OI 24 h) use the history available,
capped at their nominal length.
"""

from __future__ import annotations

import bisect
import math
import statistics
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Sequence

from src.common.errors import SnapshotInvalid
from src.state.orderbook import BookState, depth_notional
from src.state.types import AssetCtx, Bar, BookLevel, BookSnapshot, FeatureSet, FeatureValue, PositionView, Trade

UTC = timezone.utc
MINUTES_PER_YEAR = 525_600


# ----------------------------------------------------------------------------- pure math
def log_return_bp(p0: float, p1: float) -> float:
    if p0 <= 0 or p1 <= 0:
        raise ValueError("prices must be positive")
    return math.log(p1 / p0) * 1e4


def ema(values: Sequence[float], n: int) -> float:
    """EMA with α = 2/(n+1), seeded with the SMA of the first n values."""
    if n < 1 or len(values) < n:
        raise ValueError(f"ema needs at least {n} values")
    alpha = 2.0 / (n + 1)
    e = sum(values[:n]) / n
    for v in values[n:]:
        e = alpha * v + (1 - alpha) * e
    return e


def realized_vol_ann_pct(log_returns_1m: Sequence[float]) -> float:
    if len(log_returns_1m) < 2:
        raise ValueError("need at least 2 returns")
    return statistics.stdev(log_returns_1m) * math.sqrt(MINUTES_PER_YEAR) * 100.0


def true_ranges(bars: Sequence[Bar]) -> list[float]:
    out = []
    for i, b in enumerate(bars):
        tr = b.high - b.low
        if i > 0:
            pc = bars[i - 1].close
            tr = max(tr, abs(b.high - pc), abs(b.low - pc))
        out.append(tr)
    return out


def atr_bp(bars: Sequence[Bar], n: int = 14) -> float:
    if not bars:
        raise ValueError("no bars")
    window = list(bars[-(n + 1):])               # one extra bar supplies the previous close
    trs = true_ranges(window)
    if len(window) > n:
        trs = trs[1:]
    return (sum(trs) / len(trs)) / bars[-1].close * 1e4


def order_book_imbalance(bids: Sequence[BookLevel], asks: Sequence[BookLevel], levels: int = 5) -> float:
    b = sum(x.size for x in bids[:levels])
    a = sum(x.size for x in asks[:levels])
    return 0.0 if a + b == 0 else (b - a) / (b + a)


def zscore(x: float, window: Sequence[float]) -> float:
    """z of x against a window that EXCLUDES x (ddof=1); 0.0 if the window is too short or flat."""
    if len(window) < 2:
        return 0.0
    sd = statistics.stdev(window)
    if sd == 0:
        return 0.0
    return (x - statistics.fmean(window)) / sd


def percentile_rank(x: float, window: Sequence[float]) -> float:
    if not window:
        return 0.5
    return sum(1 for v in window if v <= x) / len(window)


def session_for(ts: datetime) -> str:
    h = ts.astimezone(UTC).hour
    return "asia" if h < 8 else ("eu" if h < 14 else "us")


# ----------------------------------------------------------------------------- engine
@dataclass(frozen=True)
class FeatureConfig:
    obi_levels: int = 5
    obi_window_s: int = 60
    spread_window_s: int = 60
    vwap_bars: int = 288
    z_window_bars: int = 288
    depth_median_days: int = 7
    range_pctl_days: int = 30
    min_warmup_bars: int = 49
    min_1m_bars: int = 31
    big_print_quantile: float = 0.99
    big_print_window_trades: int = 50_000


@dataclass(frozen=True)
class _Sample:
    ts: datetime
    value: float


class FeatureEngine:
    def __init__(self, symbol: str, cfg: FeatureConfig | None = None) -> None:
        self.symbol = symbol
        self.cfg = cfg or FeatureConfig()
        bars_30d = self.cfg.range_pctl_days * 288
        self.bars5: deque[Bar] = deque(maxlen=max(bars_30d, self.cfg.vwap_bars) + 1)
        self.bars1: deque[Bar] = deque(maxlen=1441)
        self.top = BookState()
        self.depth = BookState()
        self.ctxs: deque[AssetCtx] = deque(maxlen=50_000)
        self._depth_hist: deque[_Sample] = deque(maxlen=self.cfg.depth_median_days * 288)
        self._range_hist: deque[_Sample] = deque(maxlen=bars_30d)
        self._fund_hist: deque[_Sample] = deque(maxlen=7 * 288)
        self._oi_hist: deque[_Sample] = deque(maxlen=24 * 12 + 12)
        self._sizes: deque[float] = deque(maxlen=self.cfg.big_print_window_trades)

    # ------------------------------------------------------------------ inputs
    def on_trade(self, t: Trade) -> None:
        self._sizes.append(t.size)

    def big_print_threshold(self) -> float | None:
        if len(self._sizes) < 100:
            return None
        s = sorted(self._sizes)
        return s[min(len(s) - 1, int(self.cfg.big_print_quantile * len(s)))]

    def on_bbo(self, snap: BookSnapshot) -> None:
        self.top.apply(snap)

    def on_book(self, snap: BookSnapshot) -> None:
        self.depth.apply(snap)
        if snap.bids and snap.asks:
            # an L2 snapshot also refreshes top of book if it is newer than the last bbo
            last = self.top.latest()
            if last is None or snap.event_ts > last.event_ts:
                self.top.apply(snap)

    def on_ctx(self, ctx: AssetCtx) -> None:
        if self.ctxs and ctx.event_ts < self.ctxs[-1].event_ts:
            return
        self.ctxs.append(ctx)

    def on_bar(self, bar: Bar) -> None:
        if bar.interval_s == 60:
            self.bars1.append(bar)
            return
        if bar.interval_s != 300:
            raise ValueError("FeatureEngine accepts 1 m and 5 m bars only")
        self.bars5.append(bar)
        t = bar.close_ts
        snap = self.depth.as_of(t)
        if snap is not None:
            self._depth_hist.append(_Sample(t, depth_notional(snap, self.cfg.obi_levels)))
        window = list(self.bars5)[-288:]
        hi, lo = max(b.high for b in window), min(b.low for b in window)
        self._range_hist.append(_Sample(t, (hi - lo) / bar.close))
        ctx = self._ctx_as_of(t)
        if ctx is not None:
            self._fund_hist.append(_Sample(t, ctx.funding_1h * 8 * 1e4))
            self._oi_hist.append(_Sample(t, ctx.open_interest))

    # ------------------------------------------------------------------ helpers
    def _ctx_as_of(self, ts: datetime) -> AssetCtx | None:
        times = [c.event_ts for c in self.ctxs]
        i = bisect.bisect_right(times, ts) - 1
        return self.ctxs[i] if i >= 0 else None

    def _bars_until(self, as_of: datetime) -> list[Bar]:
        return [b for b in self.bars5 if b.close_ts <= as_of]

    @staticmethod
    def _close_at_or_before(bars: Sequence[Bar], ts: datetime) -> Bar | None:
        cand = [b for b in bars if b.close_ts <= ts]
        return cand[-1] if cand else None

    @staticmethod
    def _hist_before(hist: Iterable[_Sample], ts: datetime) -> list[float]:
        return [s.value for s in hist if s.ts < ts]

    def r5m_sigma_bp(self, as_of: datetime) -> float:
        closes = [b.close for b in self._bars_until(as_of)][-289:]
        rets = [log_return_bp(a, b) for a, b in zip(closes, closes[1:])]
        return statistics.stdev(rets) if len(rets) >= 2 else 0.0

    # ------------------------------------------------------------------ compute
    def compute(self, as_of: datetime, position: PositionView) -> FeatureSet:
        cfg = self.cfg
        bars = self._bars_until(as_of)
        if not bars or bars[-1].close_ts != as_of:
            raise SnapshotInvalid(f"5 m bar closing at {as_of} not available")
        if len(bars) < cfg.min_warmup_bars:
            raise SnapshotInvalid(f"warm-up incomplete: {len(bars)}/{cfg.min_warmup_bars} bars")
        bars1 = [b for b in self.bars1 if b.close_ts <= as_of]
        if len(bars1) < cfg.min_1m_bars:
            raise SnapshotInvalid(f"warm-up incomplete: {len(bars1)}/{cfg.min_1m_bars} 1 m bars")
        last = bars[-1]
        close = last.close
        vals: dict[str, FeatureValue] = {}

        def put(group: str, field: str, value: float | int | str, ev: datetime, rv: datetime) -> None:
            if isinstance(value, float) and not math.isfinite(value):
                raise SnapshotInvalid(f"non-finite feature {field}")
            name = f"{group}:{field}"
            vals[name] = FeatureValue(name, value, ev, rv)

        bev, brv = last.last_event_ts, last.last_recv_ts

        def ret_over(minutes: int) -> float:
            ref = self._close_at_or_before(bars[:-1], as_of - timedelta(minutes=minutes))
            if ref is None:
                raise SnapshotInvalid(f"no bar {minutes} min before {as_of}")
            return log_return_bp(ref.close, close)

        put("bar", "px.r_5m_bp", ret_over(5), bev, brv)
        put("bar", "px.r_1h_bp", ret_over(60), bev, brv)
        put("bar", "px.r_4h_bp", ret_over(240), bev, brv)
        vw = bars[-cfg.vwap_bars:]
        vol_sum = sum(b.volume for b in vw)
        vwap = sum((b.high + b.low + b.close) / 3 * b.volume for b in vw) / vol_sum if vol_sum > 0 else close
        put("bar", "px.vs_vwap_bp", (close - vwap) / vwap * 1e4, bev, brv)
        closes = [b.close for b in bars]
        e50 = ema(closes, min(50, len(closes)))
        put("bar", "px.vs_ema50_bp", (close - e50) / e50 * 1e4, bev, brv)
        if len(closes) >= 25:
            e20_now, e20_prev = ema(closes, 20), ema(closes[:-5], 20)
            slope = (e20_now - e20_prev) / e20_prev / 5 * 1e4
        else:
            slope = 0.0
        put("bar", "px.ema20_slope", slope, bev, brv)

        b1ev, b1rv = bars1[-1].last_event_ts, bars1[-1].last_recv_ts
        c1 = [b.close for b in bars1]
        r1 = [math.log(b / a) for a, b in zip(c1, c1[1:])]
        rv1 = realized_vol_ann_pct(r1[-60:])
        rv24 = realized_vol_ann_pct(r1[-1440:])
        put("bar", "vol.rv_1h_pct", rv1, b1ev, b1rv)
        put("bar", "vol.rv_24h_pct", rv24, b1ev, b1rv)
        put("bar", "vol.rv_ratio", rv1 / rv24 if rv24 > 0 else 1.0, b1ev, b1rv)
        put("bar", "vol.atr_bp", atr_bp(bars, 14), bev, brv)
        cur_range = next((s.value for s in reversed(self._range_hist) if s.ts == as_of), None)
        hist_range = self._hist_before(self._range_hist, as_of)
        put("bar", "vol.rng_pctl_30d", percentile_rank(cur_range, hist_range) if cur_range is not None else 0.5,
            bev, brv)

        # top of book (bbo): spread
        top = self.top.as_of(as_of)
        if top is None:
            raise SnapshotInvalid("no top-of-book before as_of")
        sp = self.top.median_spread_bp(as_of - timedelta(seconds=cfg.spread_window_s), as_of)
        if sp is None:
            raise SnapshotInvalid("no spread observations")
        put("book", "flow.spread_bp", sp, top.event_ts, top.recv_ts)

        # depth (l2Book): imbalance and depth
        d = self.depth.as_of(as_of)
        if d is None:
            raise SnapshotInvalid("no L2 book before as_of")
        w = timedelta(seconds=cfg.obi_window_s)
        o_now = self.depth.obi_time_weighted(cfg.obi_levels, as_of - w, as_of)
        o_prev = self.depth.obi_time_weighted(cfg.obi_levels, as_of - timedelta(minutes=5) - w,
                                              as_of - timedelta(minutes=5))
        if o_now is None:
            raise SnapshotInvalid("no OBI observations")
        put("depth", "flow.obi", o_now, d.event_ts, d.recv_ts)
        put("depth", "flow.obi_d5m", o_now - (o_prev if o_prev is not None else o_now), d.event_ts, d.recv_ts)
        dhist = self._hist_before(self._depth_hist, as_of)
        dnow = depth_notional(d, cfg.obi_levels)
        put("depth", "flow.depth_vs_7d", dnow / statistics.median(dhist) if dhist and statistics.median(dhist) > 0
            else 1.0, d.event_ts, d.recv_ts)

        # trade flow (bar)
        put("bar", "flow.taker_buy", last.taker_buy_volume / last.volume if last.volume > 0 else 0.5, bev, brv)
        prev = bars[-cfg.z_window_bars - 1:-1]
        put("bar", "flow.trades_z", zscore(last.trade_count, [b.trade_count for b in prev]), bev, brv)
        put("bar", "flow.vol_z", zscore(last.volume, [b.volume for b in prev]), bev, brv)
        put("bar", "flow.big_prints", min(last.big_prints, 99), bev, brv)

        # derivatives context
        ctx = self._ctx_as_of(as_of)
        if ctx is None:
            raise SnapshotInvalid("no asset context before as_of")
        fund = ctx.funding_1h * 8 * 1e4
        put("ctx", "deriv.fund_8h_bp", fund, ctx.event_ts, ctx.recv_ts)
        put("ctx", "deriv.fund_z", zscore(fund, self._hist_before(self._fund_hist, as_of)), ctx.event_ts, ctx.recv_ts)
        oi_hist = [s for s in self._oi_hist if s.ts < as_of]

        def oi_change(minutes: int) -> float:
            target = as_of - timedelta(minutes=minutes)
            older = [s for s in oi_hist if s.ts <= target] or oi_hist[:1]
            base = older[-1].value if older else ctx.open_interest
            return (ctx.open_interest / base - 1.0) * 100.0 if base > 0 else 0.0

        put("ctx", "deriv.oi_1h_pct", oi_change(60), ctx.event_ts, ctx.recv_ts)
        put("ctx", "deriv.oi_24h_pct", oi_change(1440), ctx.event_ts, ctx.recv_ts)
        put("ctx", "deriv.basis_bp", (ctx.mark_px - ctx.oracle_px) / ctx.oracle_px * 1e4, ctx.event_ts, ctx.recv_ts)

        # own position + session (known at as_of)
        put("pos", "pos.side", position.side, as_of, as_of)
        put("pos", "pos.upnl_r", position.upnl_r, as_of, as_of)
        put("pos", "pos.bars_held", position.bars_held, as_of, as_of)
        put("clock", "sess", session_for(as_of), as_of, as_of)
        return FeatureSet(symbol=self.symbol, as_of_ts=as_of, values=vals)
