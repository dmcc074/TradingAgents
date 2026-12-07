"""W0 cost-feasible trade structure grid (specs/05_w0_structure_grid.md). OFFLINE ONLY: never imported by the trader.

For signal-free entries it measures, per bracket shape and cost case, the win rate, the net payoff and therefore the
win-rate LIFT a signal would need. ``label_bracket`` (src/backtest/bracket_labeler.py) is the reference; the numpy
path here is a speed path proven equal to it by tests/unit/backtest/test_structure_passage.py.

Timing: decision at the close of bar T; entry at the OPEN of bar T+1 (index ``e``); barriers scanned over bars
e .. e+h-1. Same-bar stop and TP → stop (the reference's conservative rule).
"""

from __future__ import annotations

import zlib
from dataclasses import dataclass, replace
from typing import Mapping, Sequence

import numpy as np

from specs.schemas import CostScenario, RiskLimits
from src.risk.kelly import breakeven_p
from src.state.types import Bar

REASONS = ("tp", "stop", "time", "incomplete")
TP, STOP, TIME, INCOMPLETE = 0, 1, 2, 3
_NO_HIT = np.iinfo(np.int64).max


# ----------------------------------------------------------------------------- costs (from config only)
@dataclass(frozen=True)
class CostCase:
    """Per-leg cost in bp (fee + slippage). Every number comes from a CostScenario; none are written here."""

    name: str
    entry_bp: float
    tp_exit_bp: float
    stop_exit_bp: float
    time_exit_bp: float
    sensitivity: bool = False       # not representable in CostScenario (exit_liquidity is locked to taker)
    reference_only: bool = False    # not an executable venue for the operator (L1: UK spot, long/flat)
    hypothetical: bool = False      # W0b what-if input (specs/07): NOT the fees of any venue

    def exit_bp(self, reason: int) -> float:
        return {TP: self.tp_exit_bp, STOP: self.stop_exit_bp, TIME: self.time_exit_bp}[reason]


def _leg(p: CostScenario, liquidity: str) -> float:
    return (p.maker_bp if liquidity == "maker" else p.taker_bp) + p.slippage_bp


def cost_cases(profiles: Mapping[str, CostScenario]) -> list[CostCase]:
    out: list[CostCase] = []
    for name in sorted(profiles):
        p = profiles[name]
        entry, exit_ = _leg(p, p.entry_liquidity), _leg(p, p.exit_liquidity)
        ref = p.venue_kind == "perp"
        out.append(CostCase(name, entry, exit_, exit_, exit_, reference_only=ref))
        if name == "uk_spot_limit":
            # SENSITIVITY: a resting TP limit fills as maker in reality; stop and time exits stay taker.
            out.append(CostCase(f"{name}+maker_tp", entry, _leg(p, "maker"), exit_, exit_, sensitivity=True))
    return out


def hypothetical_cases(round_trips_bp: Sequence[float]) -> list[CostCase]:
    """W0b what-if costs (specs/07_w0b_cost_sweep.md): N bp round trip → N/2 on entry and N/2 on every exit leg.

    Operator-supplied sweep inputs, labelled HYPOTHETICAL everywhere. They are never venue data and never a profile.
    """
    out = []
    for rt in round_trips_bp:
        rt = float(rt)
        if not (0 < rt <= 500):
            raise ValueError(f"hypothetical round trip must be in (0, 500] bp, got {rt:g}")
        half = rt / 2
        out.append(CostCase(f"hypo_rt{rt:g}", half, half, half, half, hypothetical=True))
    return out


# ----------------------------------------------------------------------------- vectorised first passage
@dataclass
class BarArrays:
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray            # noqa: E741  (OHLC naming)
    c: np.ndarray
    open_s: np.ndarray       # open time, epoch seconds (int64)
    interval_s: int

    @classmethod
    def from_bars(cls, bars: Sequence[Bar]) -> "BarArrays":
        if not bars:
            raise ValueError("no bars")
        iv = bars[0].interval_s
        return cls(np.array([b.open for b in bars], dtype=np.float64),
                   np.array([b.high for b in bars], dtype=np.float64),
                   np.array([b.low for b in bars], dtype=np.float64),
                   np.array([b.close for b in bars], dtype=np.float64),
                   np.array([int(b.open_ts.timestamp()) for b in bars], dtype=np.int64), iv)

    @property
    def n(self) -> int:
        return int(self.o.shape[0])


@dataclass(frozen=True)
class Hits:
    stop_k: np.ndarray       # 0-based offset of the first stop-touching bar from the entry bar, or _NO_HIT
    tp_k: np.ndarray
    long: bool
    stop_frac: float
    tp_frac: float


def entry_prices(arr: BarArrays, entries: np.ndarray) -> np.ndarray:
    return arr.o[entries]


def first_hits(arr: BarArrays, entries: np.ndarray, *, long: bool, stop_frac: float, tp_frac: float,
               max_h: int) -> Hits:
    """First bar (offset k ≥ 0 from the entry bar) touching each barrier within max_h bars, clipped to the data."""
    entries = np.asarray(entries, dtype=np.int64)
    px = arr.o[entries]
    # Same float formulas as label_bracket, so exact touches agree bit for bit.
    stop_px = px * (1 - stop_frac) if long else px * (1 + stop_frac)
    tp_px = px * (1 + tp_frac) if long else px * (1 - tp_frac)
    stop_k = np.full(entries.shape, _NO_HIT, dtype=np.int64)
    tp_k = np.full(entries.shape, _NO_HIT, dtype=np.int64)
    for k in range(max_h):
        idx = entries + k
        live = idx < arr.n
        if not live.any():
            break
        j = np.where(live, idx, 0)
        if long:
            s_hit, t_hit = arr.l[j] <= stop_px, arr.h[j] >= tp_px
        else:
            s_hit, t_hit = arr.h[j] >= stop_px, arr.l[j] <= tp_px
        s_new = live & s_hit & (stop_k == _NO_HIT)
        t_new = live & t_hit & (tp_k == _NO_HIT)
        stop_k[s_new] = k
        tp_k[t_new] = k
    return Hits(stop_k, tp_k, long, stop_frac, tp_frac)


def classify(arr: BarArrays, entries: np.ndarray, hits: Hits, horizon: int
             ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(reason code, exit price, bars used) per entry for one horizon; mirrors label_bracket exactly."""
    entries = np.asarray(entries, dtype=np.int64)
    avail = np.minimum(horizon, arr.n - entries)           # bars actually present in the window
    first = np.minimum(hits.stop_k, hits.tp_k)
    hit = first < avail
    is_stop = hit & (hits.stop_k == first)                 # same bar → stop
    is_tp = hit & ~is_stop
    full = avail >= horizon
    is_time = ~hit & full
    reason = np.full(entries.shape, INCOMPLETE, dtype=np.int8)
    reason[is_tp], reason[is_stop], reason[is_time] = TP, STOP, TIME
    px = arr.o[entries]
    stop_px = px * (1 - hits.stop_frac) if hits.long else px * (1 + hits.stop_frac)
    tp_px = px * (1 + hits.tp_frac) if hits.long else px * (1 - hits.tp_frac)
    exit_px = np.full(entries.shape, np.nan)
    exit_px[is_stop], exit_px[is_tp] = stop_px[is_stop], tp_px[is_tp]
    last = np.clip(entries + horizon - 1, 0, arr.n - 1)
    exit_px[is_time] = arr.c[last[is_time]]
    used = np.where(hit, first + 1, avail).astype(np.int64)
    return reason, exit_px, used


def valid_entries(arr: BarArrays, entries: np.ndarray, *, horizon: int) -> np.ndarray:
    """True iff entry e has a decision bar e-1 and bars e-1 .. e+horizon-1 are present and contiguous."""
    entries = np.asarray(entries, dtype=np.int64)
    step = np.diff(arr.open_s) != arr.interval_s          # gap[j-1] → bar j does not follow bar j-1
    gap_at = np.concatenate([[0], step.astype(np.int64)])
    csum = np.concatenate([[0], np.cumsum(gap_at)])        # csum[i] = gaps at bars < i
    end = entries + horizon                                # exclusive
    fits = (entries >= 1) & (end <= arr.n)
    endc = np.clip(end, 0, arr.n)
    startc = np.clip(entries, 0, arr.n)
    no_gap = (csum[endc] - csum[startc]) == 0              # no gap at bars e .. e+h-1 (gap at e ⇒ e-1→e jump)
    return fits & no_gap


# --- grid defaults (structure shapes and verdict thresholds; NOT fees, which come only from config) ----------
DEFAULT_STOPS_BP = (50, 75, 100, 150, 200, 300, 400)
DEFAULT_RATIOS = (1.5, 2.0, 3.0)
DEFAULT_HORIZONS = (12, 48, 144, 288)          # 1 h, 4 h, 12 h, 24 h of 5 m bars
CANDIDATE_LIFT = 0.05                          # [DEFAULT] ≤ 5 pts of win-rate lift needed
INFEASIBLE_LIFT = 0.10                         # [DEFAULT] > 10 pts → not worth a signal
MIN_N_IND = 200                                # [DEFAULT] independent outcomes for a CANDIDATE
MIN_HALF_N = 30                                # a half-year counts toward stability only with this many
DRIFT_GAP = 0.05                               # |long − short| win rate above this → drift-dominated
N_BOOT = 1000
EDGE_BUFFER = RiskLimits().edge_buffer         # the same buffer the live sizer uses (spec 01 §2.4)


@dataclass(frozen=True, order=True)
class Cell:
    side: str            # "long" | "short"
    stop_bp: int
    tp_ratio: float
    horizon: int         # bars

    @property
    def long(self) -> bool:
        return self.side == "long"

    @property
    def stop_frac(self) -> float:
        return self.stop_bp / 1e4

    @property
    def tp_frac(self) -> float:
        return self.stop_bp * self.tp_ratio / 1e4


def make_cells(*, stops_bp: Sequence[int] = DEFAULT_STOPS_BP, ratios: Sequence[float] = DEFAULT_RATIOS,
               horizons: Sequence[int] = DEFAULT_HORIZONS, sides: Sequence[str] = ("long", "short")) -> list[Cell]:
    return sorted(Cell(sd, int(s), float(r), int(h)) for sd in sides for s in stops_bp for r in ratios for h in horizons)


def _unit(stop_frac: float, cost: CostCase) -> float:
    """1 R: what a stop-out loses, including entry and stop-exit costs."""
    return stop_frac + (cost.entry_bp + cost.stop_exit_bp) / 1e4


def tp_r(cell: Cell, cost: CostCase) -> float:
    """R earned when the take-profit is hit. ≤ 0 means a winning trade still loses money."""
    return (cell.tp_frac - (cost.entry_bp + cost.tp_exit_bp) / 1e4) / _unit(cell.stop_frac, cost)


def net_ret(reasons: np.ndarray, exit_px: np.ndarray, entry_px: np.ndarray, *, long: bool,
            cost: CostCase) -> np.ndarray:
    """Net return per trade as a fraction of notional: gross move minus the entry leg and the exit leg taken."""
    gross = exit_px / entry_px - 1 if long else 1 - exit_px / entry_px
    exit_bp = np.select([reasons == TP, reasons == STOP, reasons == TIME],
                        [cost.tp_exit_bp, cost.stop_exit_bp, cost.time_exit_bp], np.nan)
    return gross - (cost.entry_bp + exit_bp) / 1e4


def net_r(reasons: np.ndarray, exit_px: np.ndarray, entry_px: np.ndarray, *, long: bool, stop_frac: float,
          cost: CostCase) -> np.ndarray:
    return net_ret(reasons, exit_px, entry_px, long=long, cost=cost) / _unit(stop_frac, cost)


def hold_returns(arr: "BarArrays", entries: np.ndarray, *, horizon: int, cost: CostCase) -> np.ndarray:
    """W0d benchmark: long from open[e] to close[e+horizon-1], no stop/TP, paying the entry and time-exit legs.

    Callers pass the same VALID entries the bracket rows use, so bracket and hold are paired entry by entry.
    """
    entries = np.asarray(entries, dtype=np.int64)
    return arr.c[entries + horizon - 1] / arr.o[entries] - 1 - (cost.entry_bp + cost.time_exit_bp) / 1e4


def independent_mask(entries: np.ndarray, horizon: int) -> np.ndarray:
    """Greedy non-overlapping subset: each picked entry starts ≥ horizon bars after the previous pick."""
    out = np.zeros(len(entries), dtype=bool)
    nxt = None
    for i, e in enumerate(np.asarray(entries).tolist()):
        if nxt is None or e >= nxt:
            out[i], nxt = True, e + horizon
    return out


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return (0.0, 1.0)
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * float(np.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / den
    return (max(0.0, centre - half), min(1.0, centre + half))


def bootstrap_mean_ci(values: np.ndarray, *, seed: int, n_boot: int = N_BOOT, alpha: float = 0.05
                      ) -> tuple[float, float]:
    """IID bootstrap of the mean. Callers pass INDEPENDENT (non-overlapping) outcomes only."""
    v = np.asarray(values, dtype=np.float64)
    if v.size == 0:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    means = np.empty(n_boot)
    chunk = max(1, min(n_boot, 20_000_000 // max(1, v.size)))
    for s in range(0, n_boot, chunk):
        m = min(chunk, n_boot - s)
        means[s:s + m] = v[rng.integers(0, v.size, size=(m, v.size))].mean(axis=1)
    return (float(np.quantile(means, alpha / 2)), float(np.quantile(means, 1 - alpha / 2)))


def half_labels(open_s: np.ndarray) -> np.ndarray:
    dt = np.asarray(open_s, dtype=np.int64).astype("datetime64[s]")
    years = dt.astype("datetime64[Y]").astype(np.int64) + 1970
    months = dt.astype("datetime64[M]").astype(np.int64) % 12 + 1
    return np.char.add(years.astype(str), np.where(months <= 6, "H1", "H2"))


@dataclass(frozen=True)
class CellResult:
    symbol: str
    cell: Cell
    cost: str
    n: int
    n_ind: int
    pct_tp: float
    pct_stop: float
    pct_time: float
    win_rate: float
    win_ci: tuple[float, float]
    tp_r: float
    b: float
    p_be: float
    lift_needed: float
    ev_r: float
    ev_ci: tuple[float, float]
    halves: tuple[tuple[str, int, float, float], ...]    # (label, n_ind, win_rate, lift_needed)
    dropped_gap: int
    dropped_incomplete: int
    drift_dominated: bool
    verdict: str = ""
    # W0d (long rows only; NaN / None on short rows): bracket vs buy-and-hold over the same entries, in bp
    ev_bp: float = float("nan")
    hold_ev_bp: float = float("nan")
    excess_bp: float = float("nan")
    excess_ci: tuple[float, float] = (float("nan"), float("nan"))
    beats_hold: bool | None = None


def summarize(symbol: str, cell: Cell, cost: CostCase, r: np.ndarray, reasons: np.ndarray, halves: np.ndarray,
              indep: np.ndarray, *, dropped_gap: int, dropped_incomplete: int, seed: int = 0,
              ret: np.ndarray | None = None, hold: np.ndarray | None = None) -> CellResult:
    n = int(r.size)
    nan = float("nan")
    wins = r > 0
    win_rate = float(wins.mean()) if n else nan
    mean_win = float(r[wins].mean()) if wins.any() else 0.0
    mean_loss = float(r[~wins].mean()) if (~wins).any() else 0.0
    b = mean_win / -mean_loss if mean_loss < 0 else (float("inf") if mean_win > 0 else 0.0)
    p_be = breakeven_p(b) if b != float("inf") else 0.0
    lift = p_be + EDGE_BUFFER - win_rate
    ind_r = r[indep]
    half_rows = []
    for label in sorted(set(halves.tolist())):
        m = halves == label
        wr = float(wins[m].mean())
        half_rows.append((label, int((m & indep).sum()), wr, p_be + EDGE_BUFFER - wr))
    frac = (lambda code: float((reasons == code).mean())) if n else (lambda code: nan)
    bench: dict = {}
    if ret is not None and n:
        bench["ev_bp"] = float(ret.mean()) * 1e4
        if hold is not None:
            diff = ret - hold                              # paired, entry by entry
            lo, hi = bootstrap_mean_ci(diff[indep], seed=seed + 1)
            bench.update(hold_ev_bp=float(hold.mean()) * 1e4, excess_bp=float(diff.mean()) * 1e4,
                         excess_ci=(lo * 1e4, hi * 1e4), beats_hold=bool(lo > 0))
    return CellResult(symbol, cell, cost.name, n, int(indep.sum()), frac(TP), frac(STOP), frac(TIME), win_rate,
                      wilson(int((ind_r > 0).sum()), int(ind_r.size)), tp_r(cell, cost), b, p_be, lift,
                      float(r.mean()) if n else nan, bootstrap_mean_ci(ind_r, seed=seed), tuple(half_rows),
                      int(dropped_gap), int(dropped_incomplete), False, **bench)


def verdict(res: CellResult) -> str:
    """CANDIDATE / MARGINAL / INFEASIBLE. Research triage only: this tool never says GO."""
    if res.tp_r <= 0 or res.lift_needed > INFEASIBLE_LIFT:
        return "INFEASIBLE"
    qualifying = [h for h in res.halves if h[1] >= MIN_HALF_N]
    stable = len(qualifying) >= 2 and all(h[3] <= CANDIDATE_LIFT for h in qualifying)
    if res.lift_needed <= CANDIDATE_LIFT and res.n_ind >= MIN_N_IND and stable and not res.drift_dominated:
        return "CANDIDATE"
    return "MARGINAL"


def flag_drift(results: Sequence[CellResult]) -> list[CellResult]:
    """Pair long/short mirrors; a win-rate gap above DRIFT_GAP marks both as drift-dominated."""
    key = lambda r: (r.symbol, r.cell.stop_bp, r.cell.tp_ratio, r.cell.horizon, r.cost)  # noqa: E731
    by: dict[tuple, dict[str, CellResult]] = {}
    for r in results:
        by.setdefault(key(r), {})[r.cell.side] = r
    out = []
    for r in results:
        pair = by[key(r)]
        drift = ("long" in pair and "short" in pair
                 and abs(pair["long"].win_rate - pair["short"].win_rate) > DRIFT_GAP)
        out.append(replace(r, drift_dominated=bool(drift)))
    return out


@dataclass(frozen=True)
class GridResult:
    results: tuple[CellResult, ...]
    costs: tuple[CostCase, ...]
    cells_tested: int
    bars: tuple[tuple[str, int], ...]


def _seed(*parts: object) -> int:
    return zlib.crc32("|".join(map(str, parts)).encode())


def run_grid(bars_by_symbol: Mapping[str, Sequence[Bar]], cells: Sequence[Cell], costs: Sequence[CostCase], *,
             stride: int = 6, seed: int = 0) -> GridResult:
    if stride < 1:
        raise ValueError("stride must be ≥ 1")
    symbols = sorted(bars_by_symbol)
    arrays = {s: BarArrays.from_bars(bars_by_symbol[s]) for s in symbols}
    entries = {s: np.arange(1, arrays[s].n, stride, dtype=np.int64) for s in symbols}
    groups: dict[tuple[str, int, float], list[Cell]] = {}
    for c in cells:
        groups.setdefault((c.side, c.stop_bp, c.tp_ratio), []).append(c)
    results: list[CellResult] = []
    for (side, stop_bp, ratio), gcells in sorted(groups.items()):
        long = side == "long"
        max_h = max(c.horizon for c in gcells)
        hits = {s: first_hits(arrays[s], entries[s], long=long, stop_frac=gcells[0].stop_frac,
                              tp_frac=gcells[0].tp_frac, max_h=max_h) for s in symbols}
        for cell in sorted(gcells):
            per: dict[str, tuple] = {}
            for s in symbols:
                arr, ent, h = arrays[s], entries[s], hits[s]
                ok = valid_entries(arr, ent, horizon=cell.horizon)
                fits = ent + cell.horizon <= arr.n
                sub = Hits(h.stop_k[ok], h.tp_k[ok], h.long, h.stop_frac, h.tp_frac)
                e = ent[ok]
                reason, exit_px, _ = classify(arr, e, sub, cell.horizon)
                per[s] = (reason, exit_px, entry_prices(arr, e), half_labels(arr.open_s[e]),
                          independent_mask(e, cell.horizon), int((fits & ~ok).sum()), int((~fits).sum()), arr, e)
            for cost in costs:
                pooled = []
                for s in symbols:
                    reason, exit_px, px, halves, indep, dg, di, arr, e = per[s]
                    ret = net_ret(reason, exit_px, px, long=long, cost=cost)
                    r = ret / _unit(cell.stop_frac, cost)
                    hold = hold_returns(arr, e, horizon=cell.horizon, cost=cost) if long else None
                    results.append(summarize(s, cell, cost, r, reason, halves, indep, dropped_gap=dg,
                                             dropped_incomplete=di, seed=_seed(seed, s, cell, cost.name),
                                             ret=ret, hold=hold))
                    pooled.append((r, reason, halves, indep, dg, di, ret, hold))
                results.append(summarize(
                    "ALL", cell, cost, np.concatenate([p[0] for p in pooled]),
                    np.concatenate([p[1] for p in pooled]), np.concatenate([p[2] for p in pooled]),
                    np.concatenate([p[3] for p in pooled]), dropped_gap=sum(p[4] for p in pooled),
                    dropped_incomplete=sum(p[5] for p in pooled), seed=_seed(seed, "ALL", cell, cost.name),
                    ret=np.concatenate([p[6] for p in pooled]),
                    hold=np.concatenate([p[7] for p in pooled]) if long else None))
    results = flag_drift(results)
    results = [replace(r, verdict=verdict(r)) for r in results]
    order = {s: i for i, s in enumerate(symbols + ["ALL"])}
    results.sort(key=lambda r: (order[r.symbol], r.cost, r.cell))
    return GridResult(tuple(results), tuple(costs), len(cells) * len(costs),
                      tuple((s, arrays[s].n) for s in symbols))


# ----------------------------------------------------------------------------- rendering (deterministic)
def _f(x: float, nd: int = 4) -> str:
    return "nan" if x != x else ("inf" if x == float("inf") else f"{x:.{nd}f}")


CSV_HEADER = ("symbol,side,stop_bp,tp_ratio,horizon_bars,cost,sensitivity,reference_only,hypothetical,n,n_ind,"
              "dropped_gap,"
              "dropped_incomplete,pct_tp,pct_stop,pct_time,win_rate,win_lo,win_hi,tp_r,b,p_be,lift_needed,ev_r,"
              "ev_lo,ev_hi,drift_dominated,verdict,ev_bp,hold_ev_bp,excess_bp,excess_lo,excess_hi,beats_hold,halves")


def render_csv(g: GridResult) -> str:
    cmap = {c.name: c for c in g.costs}
    lines = [CSV_HEADER]
    for r in g.results:
        c = cmap[r.cost]
        halves = ";".join(f"{lab}:{n}:{_f(wr)}:{_f(lf)}" for lab, n, wr, lf in r.halves)
        lines.append(",".join([
            r.symbol, r.cell.side, str(r.cell.stop_bp), _f(r.cell.tp_ratio, 1), str(r.cell.horizon), r.cost,
            str(c.sensitivity).lower(), str(c.reference_only).lower(), str(c.hypothetical).lower(), str(r.n), str(r.n_ind), str(r.dropped_gap),
            str(r.dropped_incomplete), _f(r.pct_tp), _f(r.pct_stop), _f(r.pct_time), _f(r.win_rate),
            _f(r.win_ci[0]), _f(r.win_ci[1]), _f(r.tp_r), _f(r.b), _f(r.p_be), _f(r.lift_needed), _f(r.ev_r),
            _f(r.ev_ci[0]), _f(r.ev_ci[1]), str(r.drift_dominated).lower(), r.verdict,
            *([_f(r.ev_bp, 2), _f(r.hold_ev_bp, 2), _f(r.excess_bp, 2), _f(r.excess_ci[0], 2), _f(r.excess_ci[1], 2),
               str(r.beats_hold).lower()] if r.beats_hold is not None else ["", "", "", "", "", ""]),
            halves]))
    return "\n".join(lines) + "\n"


def _pts(x: float) -> str:
    return "n/a" if x != x else f"{x * 100:+.1f}"


def render_markdown(g: GridResult, meta: Mapping[str, object]) -> str:
    cmap = {c.name: c for c in g.costs}
    pooled = [r for r in g.results if r.symbol == "ALL"]
    horizons = sorted({r.cell.horizon for r in pooled})
    out = [
        "# W0 — Cost-feasible trade structure grid",
        "",
        "Research triage from `python -m src.backtest.structure_cli` (specs/05_w0_structure_grid.md). Signal-free "
        "entries only. It ranks bracket shapes by how much win-rate LIFT a signal would need after costs. It never "
        "recommends trading; the operator picks a structure, which then becomes a config candidate.",
        "",
        "## Inputs",
        "",
        f"- Symbols: {meta.get('symbols')}; months: {meta.get('months')}; 5 m bars: {meta.get('bars')}; "
        f"gaps: {meta.get('gaps')}; irregular rows dropped: {meta.get('dropped_rows', 0)}; entry stride: "
        f"{meta.get('stride')} bars; input digest: `{meta.get('digest')}`",
        f"- {g.cells_tested} cells tested (shape × cost case), each also split per symbol. Fees from "
        "`config/cost_profiles.toml`; edge buffer "
        f"{EDGE_BUFFER * 100:.0f} pts (RiskLimits.edge_buffer).",
        "",
        "## Caveats (read before using any number)",
        "",
        "- Binance spot 5 m prices are a proxy for a UK spot venue's price path [STATED, not verified].",
        "- Maker legs assume a 100 % fill rate. This flatters every maker row.",
        "- `uk_spot_limit+maker_tp` is a SENSITIVITY: a resting take-profit as maker, which `CostScenario` "
        "cannot express (exits are locked to taker).",
        "- Long win rates contain the sample's market drift. Rows where |long − short| win rate exceeds "
        f"{DRIFT_GAP * 100:.0f} pts are flagged as drift-dominated (`*`) and cannot be CANDIDATE.",
        "- Short rows are a drift control and are not executable under L1 (UK spot, long/flat). "
        "`perps` rows are reference only.",
        f"- Multiple testing: {g.cells_tested} cells were tested. CANDIDATE therefore also requires lift ≤ "
        f"{CANDIDATE_LIFT * 100:.0f} pts in every half-year with ≥ {MIN_HALF_N} independent outcomes, not just on "
        "average.",
        "- A signal-free win rate is a floor, not a forecast. The lift is what a signal must ADD, out of sample.",
        "- Buy-and-hold over a bull-heavy sample is a high bar for a long/flat strategy. A legitimate answer is that "
        "brackets mostly cut exposure and do not add return.",
        *(["- `hypo_rt<N>` rows are a HYPOTHETICAL cost sweep: N bp round trip split evenly across entry and exit. "
           "They are what-if inputs, not fees of any venue."] if any(c.hypothetical for c in g.costs) else []),
        "",
        "## Verdict rule",
        "",
        f"- INFEASIBLE: a take-profit hit loses money after costs (`tp_r ≤ 0`), or lift needed > "
        f"{INFEASIBLE_LIFT * 100:.0f} pts.",
        f"- CANDIDATE: lift needed ≤ {CANDIDATE_LIFT * 100:.0f} pts, ≥ {MIN_N_IND} independent outcomes, stable in "
        "every qualifying half-year, and not drift-dominated.",
        "- MARGINAL: everything else.",
        "",
        "## CANDIDATE rows (both symbols pooled)",
        "",
    ]
    cands = sorted((r for r in pooled if r.verdict == "CANDIDATE"), key=lambda r: (r.lift_needed, r.cost, r.cell))
    if not cands:
        out.append("None.")
    else:
        out += ["| cost | side | stop bp | TP/stop | horizon | win % | p_be % | lift pts | EV R [95 % CI] | n_ind |",
                "|---|---|---|---|---|---|---|---|---|---|"]
        for r in cands:
            out.append(f"| {r.cost} | {r.cell.side} | {r.cell.stop_bp} | {r.cell.tp_ratio:.1f} | {r.cell.horizon} | "
                       f"{r.win_rate * 100:.1f} | {r.p_be * 100:.1f} | {_pts(r.lift_needed)} | {_f(r.ev_r, 3)} "
                       f"[{_f(r.ev_ci[0], 3)}, {_f(r.ev_ci[1], 3)}] | {r.n_ind} |")
    out += _sweep_section(g, pooled)
    out += _hold_section(g, pooled)
    out += ["", "## Lift needed, long side, both symbols pooled (pts; C/M/I = verdict; * = drift-dominated)", "",
            "`TP<0`: the take-profit is smaller than the round-trip cost, so even a winning trade loses money.", ""]
    for cname in sorted(cmap, key=lambda n: (cmap[n].hypothetical, cmap[n].entry_bp + cmap[n].tp_exit_bp, n)):
        c = cmap[cname]
        tag = (" — HYPOTHETICAL (not venue data)" if c.hypothetical else
               " — SENSITIVITY" if c.sensitivity else (" — reference only" if c.reference_only else ""))
        out += [f"### {cname}{tag}", "",
                f"Per-leg cost bp: entry {c.entry_bp:g}, TP exit {c.tp_exit_bp:g}, stop exit {c.stop_exit_bp:g}, "
                f"time exit {c.time_exit_bp:g}.", "",
                "| stop bp | TP/stop | " + " | ".join(f"{h} bars" for h in horizons) + " |",
                "|---|---|" + "---|" * len(horizons)]
        rows = {(r.cell.stop_bp, r.cell.tp_ratio, r.cell.horizon): r
                for r in pooled if r.cost == cname and r.cell.side == "long"}
        for stop_bp, ratio in sorted({(k[0], k[1]) for k in rows}):
            cells = []
            for h in horizons:
                r = rows.get((stop_bp, ratio, h))
                if r is None:
                    cells.append("")
                elif r.tp_r <= 0:                       # a TP hit still loses money: lift is meaningless
                    cells.append("TP<0 I")
                else:
                    cells.append(f"{_pts(r.lift_needed)} {r.verdict[0]}{'*' if r.drift_dominated else ''}")
            out.append(f"| {stop_bp} | {ratio:.1f} | " + " | ".join(cells) + " |")
        out.append("")
    out += ["Full per-symbol and short-side detail, CIs and half-year splits are in the matching `.csv`.", ""]
    return "\n".join(out)


def _sweep_section(g: GridResult, pooled: Sequence[CellResult]) -> list[str]:
    """W0b: best pooled LONG cell per hypothetical round trip, in numeric order, plus the CANDIDATE threshold."""
    hyp = sorted((c for c in g.costs if c.hypothetical), key=lambda c: c.entry_bp + c.tp_exit_bp)
    if not hyp:
        return []
    out = ["", "## Cost sweep (hypothetical, long side, pooled)", "",
           "What-if round-trip costs, not venue data. The lowest lift needed over all long shapes at each cost.", "",
           "| round trip bp | best cell (stop bp / TP:stop / horizon bars) | lift pts | verdict | CANDIDATE cells | "
           "MARGINAL cells |", "|---|---|---|---|---|---|"]
    top = None
    for c in hyp:
        rows = [r for r in pooled if r.cost == c.name and r.cell.side == "long"]
        if not rows:
            continue
        best = min(rows, key=lambda r: (r.lift_needed if r.lift_needed == r.lift_needed else float("inf"), r.cell))
        n_c = sum(r.verdict == "CANDIDATE" for r in rows)
        n_m = sum(r.verdict == "MARGINAL" for r in rows)
        rt = c.entry_bp + c.tp_exit_bp
        if n_c:
            top = rt
        out.append(f"| {rt:g} | {best.cell.stop_bp} / {best.cell.tp_ratio:.1f} / {best.cell.horizon} | "
                   f"{_pts(best.lift_needed)} | {best.verdict} | {n_c} | {n_m} |")
    out += ["", "Highest swept round trip with a long CANDIDATE: "
            + (f"{top:g} bp" if top is not None else "none in the swept range")]
    return out


def _hold_section(g: GridResult, pooled: Sequence[CellResult]) -> list[str]:
    """W0d: per cost case, the long cell with the highest paired excess over buy-and-hold, and how many cells beat it."""
    longs = [r for r in pooled if r.cell.side == "long" and r.beats_hold is not None]
    if not longs:
        return []
    cmap = {c.name: c for c in g.costs}
    out = ["", "## Bracket vs buy-and-hold (long, pooled)", "",
           "Paired by entry: the same entry price, window and costs; hold has no stop or take-profit. bp per trade.", "",
           "| cost | best cell (stop / TP:stop / horizon) | bracket EV bp | hold EV bp | excess bp [95 % CI] | "
           "beats hold |", "|---|---|---|---|---|---|"]
    counts = []
    for name in sorted(cmap, key=lambda n: (cmap[n].hypothetical, cmap[n].entry_bp + cmap[n].tp_exit_bp, n)):
        rows = [r for r in longs if r.cost == name]
        if not rows:
            continue
        # highest excess; ties → the smaller cell (deterministic)
        best = min(rows, key=lambda r: (-(r.excess_bp if r.excess_bp == r.excess_bp else float("-inf")), r.cell))
        out.append(f"| {name} | {best.cell.stop_bp} / {best.cell.tp_ratio:.1f} / {best.cell.horizon} | "
                   f"{_f(best.ev_bp, 1)} | {_f(best.hold_ev_bp, 1)} | {_f(best.excess_bp, 1)} "
                   f"[{_f(best.excess_ci[0], 1)}, {_f(best.excess_ci[1], 1)}] | {'yes' if best.beats_hold else 'no'} |")
        above = sum(r.excess_ci[0] > 0 for r in rows)
        below = sum(r.excess_ci[1] < 0 for r in rows)
        counts.append(f"- {name}: excess CI above 0: {above} of {len(rows)} cells; below 0: {below}.")
    return out + [""] + counts
