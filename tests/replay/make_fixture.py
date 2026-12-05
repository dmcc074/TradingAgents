"""Seeded SYNTHETIC market fixture in the Hyperliquid wire format (source="synthetic").

Not market data: a reproducible price path (trend / chop / selloff phases with volatility clustering) used only to
exercise the pipeline end to end. Written through the production EventWriter, so files are sealed .jsonl.gz with
.sha256 sidecars exactly like recorder output.

    python -m tests.replay.make_fixture OUT_DIR [--hours 12] [--seed 7]
"""

from __future__ import annotations

import argparse
import math
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

from specs.schemas import RawEvent
from src.common.clock import ReplayClock
from src.marketdata.event_store import EventWriter

UTC = timezone.utc
START = datetime(2026, 11, 30, 6, 0, tzinfo=UTC)
RECV_LAG = timedelta(milliseconds=40)
# (fraction of the run, drift per hour, vol multiplier)
PHASES = ((0.35, 0.000, 1.0), (0.20, 0.006, 0.9), (0.15, 0.000, 1.3), (0.15, -0.008, 1.8), (0.15, 0.003, 1.0))


def _ms(ts: datetime) -> int:
    return int(ts.timestamp() * 1000)


def generate(out_dir: Path, *, hours: float = 12.0, seed: int = 7, symbol: str = "BTC",
             start: datetime = START, px0: float = 95_000.0) -> list[Path]:
    rng = random.Random(seed)
    clock = ReplayClock(start)
    writer = EventWriter(Path(out_dir), clock)
    seq = 0
    total_s = int(hours * 3600)
    px, vol_state, oi = px0, 1.0, 25_000.0
    sigma_2s = 0.45 / math.sqrt(365 * 24 * 1800)          # ~45 % annualised per 2 s step

    def emit(channel: str, ev_ts: datetime, payload: dict) -> None:
        nonlocal seq
        seq += 1
        recv = ev_ts + RECV_LAG
        clock.advance_to(max(recv, clock.now()))
        writer.write(RawEvent(source="synthetic", channel=channel, symbol=symbol, event_ts=ev_ts, recv_ts=recv,  # type: ignore[arg-type]
                              seq=seq, payload=payload))

    bounds, acc = [], 0.0
    for frac, drift, vm in PHASES:
        acc += frac
        bounds.append((acc * total_s, drift, vm))
    tid = 0
    for step in range(0, total_s, 2):
        t = start + timedelta(seconds=step)
        drift, vm = next(((d, v) for b, d, v in bounds if step < b), bounds[-1][1:])
        vol_state = max(0.4, min(3.0, vol_state * math.exp(rng.gauss(0, 0.03)) + 0.002 * (1 - vol_state)))
        ret = drift / 1800 + rng.gauss(0, sigma_2s * vm * vol_state)
        px *= math.exp(ret)
        half = max(0.5, px * 0.4e-4 * vm)                  # ~0.8 bp spread
        bid, ask = round(px - half, 1), round(px + half, 1)
        # trade first (it happened during the last 2 s), then the book that results
        tid += 1
        side = "B" if ret >= 0 else "A"
        size = round(abs(rng.lognormvariate(-3.0, 1.0)) * vol_state, 5) or 0.001
        trade_px = ask if side == "B" else bid
        emit("trades", t + timedelta(milliseconds=500), {"data": [
            {"coin": symbol, "side": side, "px": f"{trade_px:.1f}", "sz": f"{size:.5f}",
             "time": _ms(t + timedelta(milliseconds=500)), "hash": f"0x{tid:016x}", "tid": tid}]})
        emit("bbo", t + timedelta(milliseconds=900), {"data": {"coin": symbol, "time": _ms(t + timedelta(milliseconds=900)),
             "bbo": [{"px": f"{bid:.1f}", "sz": f"{rng.uniform(1, 6):.4f}", "n": 3},
                     {"px": f"{ask:.1f}", "sz": f"{rng.uniform(1, 6):.4f}", "n": 3}]}})
        if step % 10 == 0:
            lv_t = t + timedelta(milliseconds=950)
            bids = [{"px": f"{bid - 1.0 * i:.1f}", "sz": f"{rng.uniform(0.5, 4) * (1.25 if ret > 0 else 1):.4f}", "n": 2}
                    for i in range(10)]
            asks = [{"px": f"{ask + 1.0 * i:.1f}", "sz": f"{rng.uniform(0.5, 4) * (1.25 if ret < 0 else 1):.4f}", "n": 2}
                    for i in range(10)]
            emit("l2Book", lv_t, {"data": {"coin": symbol, "time": _ms(lv_t), "levels": [bids, asks]}})
        if step % 30 == 0:
            oi *= math.exp(rng.gauss(0, 0.0008) + 0.5 * ret)
            funding = 0.0000125 + 0.00002 * drift / 0.006 + rng.gauss(0, 0.000002)
            emit("assetCtx", t + timedelta(milliseconds=980), {"ctx": {
                "funding": f"{funding:.8f}", "openInterest": f"{oi:.3f}", "markPx": f"{px:.1f}",
                "oraclePx": f"{px * (1 - 0.0001):.1f}", "midPx": f"{(bid + ask) / 2:.1f}", "premium": "0.0001"}})
    writer.close()
    return sorted(Path(out_dir).rglob("*.jsonl.gz"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("out", type=Path)
    ap.add_argument("--hours", type=float, default=12.0)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args(argv)
    files = generate(a.out, hours=a.hours, seed=a.seed)
    print(f"wrote {len(files)} sealed files under {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
