"""Daily digest to the operator's phone (specs/09 G1-G4): one plain-text ntfy message after the nightly review.

    python -m src.ops.digest [--dry-run] [--candidates-dir DIR]

Every figure comes from the dashboard's read-only snapshot (src.dashboard.reader: the same numbers the operator sees
on the page) plus the 30-day expected calibration error. Nothing is invented: missing data renders as "n/a (why)".
The body stays under ntfy's 4 KiB message limit (larger bodies become attachments).

Opt-in: without TA_DIGEST_TOKEN nothing is sent (exit 0). At most one digest per UTC day: ta-nightly's OnSuccess= and
the 07:00 UTC fallback timer both run this, and a marker file in TA_OPS_STATE_DIR keeps the second one quiet. A
failed send exits 1 (OnFailure= alert) and writes no marker, so the fallback timer retries. The token is never
printed. --dry-run prints the digest and sends nothing.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from src.common.config import project_root
from src.dashboard.reader import (
    BRIER_LOOKBACK,
    JEV_ORIGIN,
    TELEMETRY_WINDOW,
    DashboardReader,
    _iso,
    _parse_ts,
    connect_ro,
    load_config,
)
from src.review.brier import ece

UTC = timezone.utc
MAX_BYTES = 3_500
ECE_BINS = 10
ATTENTION_MAX, LINE_MAX = 8, 160
DEFAULT_URL = "http://127.0.0.1:8090"
DEFAULT_STATE_DIR = "/var/lib/tradingagents/ops"
OPS_TOPIC = "ta-ops"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
SEND_TIMEOUT_S = 15

Sender = Callable[[str, str, str, str, str], bool]


# ---------------------------------------------------------------- inputs
@dataclass
class DigestInputs:
    now: datetime
    snapshot: dict[str, Any]
    ece: float | None
    ece_n: int
    ece_why: str | None              # why ECE is missing
    nightly_day: date                # the UTC day last night's review covered
    calibration_candidate: bool
    threshold_proposal: bool


def _ece(reader: DashboardReader, now: datetime) -> tuple[float | None, int, str | None]:
    """30-day ECE over the same outcomes (origin, window) as the snapshot's Brier score. Read-only."""
    try:
        db = connect_ro(reader.cfg.journal_path)
    except sqlite3.Error as exc:
        return None, 0, f"journal unreadable: {type(exc).__name__}"
    if db is None:
        return None, 0, "no journal"
    try:
        rows = db.execute("SELECT p_dir, label FROM outcomes WHERE origin = ? AND as_of_ts >= ?",
                          (JEV_ORIGIN, _iso(now - BRIER_LOOKBACK))).fetchall()
    except sqlite3.Error as exc:
        return None, 0, f"outcomes unreadable: {type(exc).__name__}"
    finally:
        db.close()
    if not rows:
        return None, 0, f"no Jev outcomes in {BRIER_LOOKBACK.days} d"
    try:
        return ece([float(p) for p, _ in rows], [int(y) for _, y in rows], ECE_BINS), len(rows), None
    except (TypeError, ValueError) as exc:
        return None, len(rows), f"bad outcome rows: {type(exc).__name__}"


def collect(reader: DashboardReader, *, candidates_dir: Path) -> DigestInputs:
    now = reader.clock()
    snap = reader.snapshot()
    value, n, why = _ece(reader, now)
    day = (now.astimezone(UTC) - timedelta(days=1)).date()
    return DigestInputs(now=now, snapshot=snap, ece=value, ece_n=n, ece_why=why, nightly_day=day,
                        calibration_candidate=(Path(candidates_dir) / f"calibration_{day.isoformat()}.json").is_file(),
                        threshold_proposal=(Path(candidates_dir) / f"proposal_{day.isoformat()}.json").is_file())


# ---------------------------------------------------------------- rendering (pure)
def _money(v: float | None) -> str:
    return "n/a" if v is None else f"{v:,.2f}"


def _age(seconds: float | None) -> str:
    if seconds is None:
        return "n/a"
    s = int(seconds)
    return f"{s} s" if s < 120 else f"{s // 60} min" if s < 7_200 else f"{s // 3600} h"


def _clip(text: str, n: int = LINE_MAX) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _attention(s: dict[str, Any]) -> list[str]:
    items = s.get("attention") or []
    if not items:
        return []
    marks = {"critical": "!", "danger": "!", "warn": "!", "info": "-"}
    lines = [f"{marks.get(a.get('level'), '-')} {_clip(a.get('msg', ''))}" for a in items[:ATTENTION_MAX]]
    if len(items) > ATTENTION_MAX:
        lines.append(f"… +{len(items) - ATTENTION_MAX} more (truncated)")
    return lines


def _account(s: dict[str, Any]) -> list[str]:
    ks = s["kill_switch"]
    kill = ("kill switch: ARMED · " + _clip((ks.get("reason") or "no reason recorded").splitlines()[0])
            if ks["tripped"] else "kill switch: clear")
    if not s.get("journal_present"):
        return ["n/a (no journal)", kill]
    a, lim = s["account"], s["limits"]
    pct = a.get("total_pnl_pct")
    lines = [f"equity {_money(a['equity'])} · total {_money(a['total_pnl'])} "
             f"({'n/a' if pct is None else format(pct, '.2%')}) · today {_money(a['daily_pnl'])}",
             f"drawdown {(a['drawdown'] or 0.0):.2%} · tier {a['drawdown_tier']} (halt at {lim['dd_halt']:.0%})",
             kill]
    m, hb = s.get("mode"), s.get("trader_heartbeat")
    trader = f"trader: {m['mode']} since {str(m['since'])[:16]}" if m else "trader: n/a (no mode recorded)"
    if hb is None or hb.get("stale"):
        trader += f" · heartbeat STALE ({_age(hb.get('age_s') if hb else None)} ago)"
    else:
        trader += f" · heartbeat {_age(hb.get('age_s'))} ago"
    return lines + [trader]


def _trading(s: dict[str, Any], now: datetime) -> list[str]:
    if not s.get("journal_present"):
        return ["n/a (no journal)"]
    if any(str(e).startswith(("trades:", "trade_details:")) for e in s.get("errors") or []):
        return ["n/a (trade details unavailable)"]
    since = now - TELEMETRY_WINDOW
    recent = [t for t in s.get("trades") or [] if (ts := _parse_ts(t.get("exit_ts"))) is not None and ts >= since]
    # The snapshot keeps the newest 50 round trips (max 12 entries a day keeps 24 h well inside that). If the
    # pipeline counted more exits than rows, say so instead of under-reporting.
    exits = (s.get("pipeline") or {}).get("exits") or 0
    partial = f" (partial: {len(recent)} of {exits} closed in 24 h)" if exits > len(recent) else ""
    if not recent:
        return ["no closed trades" + partial]
    wins = sum(1 for t in recent if (t["net_pnl"] or 0.0) > 0)
    net = sum(t["net_pnl"] or 0.0 for t in recent)
    fees = sum(t["fees"] or 0.0 for t in recent)
    slip = sum(t["slippage_est"] or 0.0 for t in recent)
    n = len(recent)
    return [f"{n} trade{'s' if n != 1 else ''} · {wins}W/{n - wins}L · net {_money(net)} · fees {_money(fees)} "
            f"· slippage est {_money(slip)}{partial}"]


def _pipeline(s: dict[str, Any], *, detail: bool) -> list[str]:
    p = s.get("pipeline")
    if p is None:
        return ["n/a (no journal)" if not s.get("journal_present") else "n/a (activity section failed)"]
    gated = p["passed"] + p["filtered"] + p["escalated"]
    lines = [f"wake checks {p['wake_checks']} · wakes {p['wakes']}",
             f"decisions {p['decisions']} (Jev {p['decisions'] - p['fallbacks']}, fallback {p['fallbacks']})",
             (f"gates passed {p['passed']} of {gated} ({p['passed'] / gated:.0%})" if gated
              else "gates: no Jev decision gated"),
             f"entries {p['entries']} · exits {p['exits']} · escalated {p['escalated']}"]
    if detail:
        tops = "; ".join(f"{f['label']} ×{f['n']}" for f in p.get("top_filters") or []) or "none"
        lines.append(_clip(f"top blocks: {tops}", 2 * LINE_MAX))
        esc = s.get("escalations") or []
        if esc:
            lines.append(_clip("escalation events: " + ", ".join(f"{e['kind']} ×{e['count']}" for e in esc)))
    return lines


def _calibration(inp: DigestInputs) -> list[str]:
    s = inp.snapshot
    b = s.get("brier")
    if b and b.get("n") and b.get("score") is not None:
        brier = f"Brier {b['score']:.4f} (n {b['n']})"
    else:
        brier = ("Brier n/a (no journal)" if not s.get("journal_present")
                 else f"Brier n/a (no Jev outcomes in {BRIER_LOOKBACK.days} d)")
    e = f"ECE {inp.ece:.4f} (n {inp.ece_n})" if inp.ece is not None else f"ECE n/a ({inp.ece_why})"
    yn = {True: "yes", False: "no"}
    return [f"{brier} · {e}",
            f"nightly {inp.nightly_day.isoformat()}: calibration candidate {yn[inp.calibration_candidate]} "
            f"· threshold proposal {yn[inp.threshold_proposal]}"]


def _recorder(s: dict[str, Any]) -> list[str]:
    r = s.get("recorder")
    if r is None:
        return ["n/a (no recorder status file)"]
    state = "STALE" if r.get("stale") else "healthy" if r.get("healthy") else "UNHEALTHY"
    disk = r.get("disk_free_gb")
    return [f"{state} · gaps {r.get('gaps', 'n/a')} · reconnects {r.get('reconnects', 'n/a')} · disk free "
            f"{'n/a' if disk is None else format(float(disk), '.1f') + ' GB'}"]


def _assemble(inp: DigestInputs, *, detail: bool) -> str:
    s = inp.snapshot
    out = [f"TradingAgents daily {inp.now.astimezone(UTC).date().isoformat()} ({s.get('execution_mode', 'n/a')})"]
    sections: list[tuple[str, list[str]]] = []
    att = _attention(s)
    if att:
        sections.append(("ATTENTION", att))
    sections += [("ACCOUNT", _account(s)), ("TRADING (24 h)", _trading(s, inp.now)),
                 ("PIPELINE (24 h)", _pipeline(s, detail=detail)), (f"CALIBRATION ({BRIER_LOOKBACK.days} d)",
                                                                     _calibration(inp)),
                 ("EDGE MONITOR", ["not built (W3)"]), ("RECORDER", _recorder(s))]
    for title, lines in sections:
        out += ["", title, *lines]
    if s.get("errors"):
        out += ["", f"data errors: {len(s['errors'])} section(s) failed; see the dashboard"]
    return "\n".join(out) + "\n"


def render(inp: DigestInputs) -> str:
    text = _assemble(inp, detail=True)
    if len(text.encode("utf-8")) > MAX_BYTES:
        text = _assemble(inp, detail=False)                 # drop per-reason detail first
    raw = text.encode("utf-8")
    if len(raw) > MAX_BYTES:                                # last resort: hard cut on a character boundary
        tail = "\n…(truncated)\n"
        cut = raw[: MAX_BYTES - len(tail.encode("utf-8"))].decode("utf-8", errors="ignore")
        text = cut.rsplit("\n", 1)[0] + tail
    return text


# ---------------------------------------------------------------- sending
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:   # never carry the token elsewhere
        return None


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def check_url(url: str) -> str:
    parts = urlsplit(url)
    if (parts.scheme == "https" and parts.hostname) or (parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS):
        return url.rstrip("/")
    raise ValueError("TA_NTFY_URL must be http://127.0.0.1, http://localhost or https://")


def send(url: str, token: str, title: str, text: str, priority: str) -> bool:
    req = urllib.request.Request(url, data=text.encode("utf-8"), method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Title": title,
                                          "Priority": priority, "Tags": "bar_chart"})
    try:
        with _OPENER.open(req, timeout=SEND_TIMEOUT_S):
            return True
    except urllib.error.HTTPError as exc:
        exc.close()
        print(f"ta-digest: send failed: HTTP {exc.code}")
    except (OSError, ValueError, http.client.HTTPException) as exc:
        print(f"ta-digest: send failed: {type(exc).__name__}")
    return False


def _last_sent(marker: Path) -> str | None:
    try:
        value = json.loads(marker.read_text(encoding="utf-8")).get("last_sent")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) else None


def _mark_sent(marker: Path, day: str) -> None:
    marker.parent.mkdir(parents=True, exist_ok=True)
    tmp = marker.with_name(marker.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"last_sent": day}, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, marker)


# ---------------------------------------------------------------- entry point
def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None, *, root: Path | None = None,
         clock: Callable[[], datetime] | None = None, sender: Sender = send) -> int:
    ap = argparse.ArgumentParser(prog="python -m src.ops.digest", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="print the digest; send nothing, write nothing")
    ap.add_argument("--candidates-dir", type=Path, default=None)
    a = ap.parse_args(argv)
    env = dict(os.environ) if env is None else dict(env)
    root = Path(root) if root is not None else project_root()
    clock = clock or (lambda: datetime.now(UTC))
    reader = DashboardReader(load_config(env, root), clock=clock)
    candidates = a.candidates_dir or root / "candidates"
    if a.dry_run:
        print(render(collect(reader, candidates_dir=candidates)), end="")
        return 0
    token = env.get("TA_DIGEST_TOKEN", "").strip()
    if not token:
        print("ta-digest: not configured (TA_DIGEST_TOKEN unset); nothing sent")
        return 0
    try:
        url = check_url(env.get("TA_NTFY_URL", "").strip() or DEFAULT_URL)
    except ValueError as exc:
        print(f"ta-digest: configuration error: {exc}")
        return 2
    marker = Path(env.get("TA_OPS_STATE_DIR", "").strip() or DEFAULT_STATE_DIR) / "digest.json"
    today = clock().astimezone(UTC).date().isoformat()
    if _last_sent(marker) == today:
        print(f"ta-digest: already sent for {today}")
        return 0
    inputs = collect(reader, candidates_dir=candidates)
    urgent = any(x.get("level") in ("critical", "danger") for x in inputs.snapshot.get("attention") or [])
    if not sender(f"{url}/{OPS_TOPIC}", token, f"TradingAgents daily {today}", render(inputs), "4" if urgent else "3"):
        print("ta-digest: send failed; no marker written (the fallback timer retries)")
        return 1
    _mark_sent(marker, today)
    print(f"ta-digest: sent for {today}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
