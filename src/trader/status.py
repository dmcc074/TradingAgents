"""Operator health check (runbook "Monitoring"): ``python -m src.main --status [--json]``.

Read-only. Opens the journal with SQLite mode=ro, so it is safe beside a running trader. Exit code 0 = healthy,
1 = needs attention (HALTED/REFUSED/DEGRADED/REDUCE_ONLY/PAUSED_DAILY, a CRITICAL escalation in the last 24 h, the
kill switch present, recorder unhealthy or stale, or no journal).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from specs.schemas import DrawdownTier, Severity
from src.common.journal import Journal, iso

UTC = timezone.utc
RECORDER_STALE = timedelta(minutes=2)
_ATTENTION_MODES = {"HALTED", "REFUSED", "DEGRADED", "REDUCE_ONLY", "PAUSED_DAILY", "BOOT", "PREFLIGHT"}


def collect_status(journal_path: Path, recorder_status_path: Path, kill_switch_path: Path,
                   now: datetime) -> dict[str, Any]:
    out: dict[str, Any] = {"now": now.isoformat(), "kill_switch_tripped": kill_switch_path.exists(),
                           "kill_switch_path": str(kill_switch_path), "attention": []}
    if out["kill_switch_tripped"]:
        out["attention"].append("kill switch is present")
    if not Path(journal_path).is_file():
        out["journal"] = None
        out["attention"].append(f"no journal at {journal_path} (trader never started here?)")
    else:
        j = Journal(journal_path, readonly=True)
        j.start_sync()
        try:
            row = j.rows("SELECT ts, to_mode, reason FROM mode_transitions ORDER BY id DESC LIMIT 1")
            out["mode"] = {"mode": row[0][1], "since": row[0][0], "reason": row[0][2]} if row else None
            if row and row[0][1] in _ATTENTION_MODES:
                out["attention"].append(f"mode {row[0][1]}: {row[0][2]}")
            st = j.load_state()
            if st:
                pf = st["portfolio"]
                resting = st["exchange"]["resting"]              # the orders that actually protect a position

                def _leg(sym: str, leg: str, key: str) -> float | None:
                    return next((o[key] for o in resting if o["symbol"] == sym and o["leg"] == leg), None)
                out["account"] = {
                    "saved_ts": st.get("saved_ts"), "cash": round(pf["cash"], 2),
                    "hwm": round(st["drawdown"]["hwm"], 2), "drawdown_tier": st["drawdown"]["tier"],
                    "day_start_equity": st["daily"]["day_start_equity"],
                    "daily_halted_until": st["daily"]["halted_until"],
                    "positions": {s: {"qty": p["qty"], "avg_px": p["avg_px"],
                                      "stop_px": _leg(s, "stop", "trigger_px"), "tp_px": _leg(s, "tp", "limit_px")}
                                  for s, p in st["exchange"]["positions"].items()},
                    "entries_today": sum(st["entries"].values()) if st["entries"] else 0,
                    "degraded_sticky": st.get("degraded_sticky", []),
                }
                naked = [s for s, p in out["account"]["positions"].items() if p["stop_px"] is None]
                if naked:
                    out["attention"].append("position(s) without a resting stop: " + ", ".join(naked))
                if st["drawdown"]["tier"] != DrawdownTier.NONE.value:
                    out["attention"].append(f"drawdown tier {st['drawdown']['tier']}")
            else:
                out["account"] = None
            since = iso(now - timedelta(hours=24))
            esc = j.rows("SELECT kind, severity, SUM(count), MAX(last_ts) FROM escalations WHERE last_ts >= ? "
                         "GROUP BY kind, severity ORDER BY MAX(last_ts) DESC", (since,))
            out["escalations_24h"] = [{"kind": k, "severity": s, "count": n, "last": t} for k, s, n, t in esc]
            crit = [e for e in out["escalations_24h"] if e["severity"] == Severity.CRITICAL.value]
            if crit:
                out["attention"].append("CRITICAL escalations in 24 h: " + ", ".join(e["kind"] for e in crit))
            last = j.rows("SELECT MAX(as_of_ts), COUNT(*) FROM decisions WHERE as_of_ts >= ?", (since,))
            out["decisions_24h"] = {"count": last[0][1], "last_as_of": last[0][0]}
            fills = j.rows("SELECT COUNT(*) FROM fills WHERE ts >= ?", (since,))
            out["fills_24h"] = fills[0][0]
        finally:
            j.close_sync()
    rec = Path(recorder_status_path)
    if rec.is_file():
        r = json.loads(rec.read_text(encoding="utf-8"))
        age = now - datetime.fromisoformat(r["ts"])
        out["recorder"] = {"healthy": r["healthy"], "status_age_s": round(age.total_seconds()),
                           "events_total": r["events_total"], "gaps": r["gaps"], "reconnects": r["reconnects"],
                           "disk_free_gb": r["disk_free_gb"]}
        if not r["healthy"] or age > RECORDER_STALE:
            out["attention"].append(f"recorder unhealthy or stale (status {round(age.total_seconds())} s old)")
    else:
        out["recorder"] = None
        out["attention"].append(f"no recorder status at {rec}")
    out["healthy"] = not out["attention"]
    return out


def format_status(s: dict[str, Any]) -> str:
    lines = [f"TradingAgents status @ {s['now']}", f"overall: {'OK' if s['healthy'] else 'ATTENTION'}"]
    for a in s["attention"]:
        lines.append(f"  ! {a}")
    m = s.get("mode")
    lines.append(f"mode: {m['mode']} since {m['since']} ({m['reason']})" if m else "mode: (no transitions)")
    a = s.get("account")
    if a:
        lines.append(f"account: cash {a['cash']}  HWM {a['hwm']}  tier {a['drawdown_tier']}  "
                     f"day-start {a['day_start_equity']}  daily pause until {a['daily_halted_until']}  "
                     f"entries today {a['entries_today']}")
        for sym, p in a["positions"].items():
            lines.append(f"  {sym}: qty {p['qty']} @ {p['avg_px']}  stop {p['stop_px']}  tp {p['tp_px']}")
        if a["degraded_sticky"]:
            lines.append(f"  sticky DEGRADED: {', '.join(a['degraded_sticky'])}")
    if "decisions_24h" in s:
        lines.append(f"24 h: decisions {s['decisions_24h']['count']} (last {s['decisions_24h']['last_as_of']}), "
                     f"fills {s['fills_24h']}")
        for e in s["escalations_24h"]:
            lines.append(f"  escalation {e['severity']:<8} {e['kind']:<22} x{e['count']}  last {e['last']}")
    r = s.get("recorder")
    if r:
        lines.append(f"recorder: {'healthy' if r['healthy'] else 'UNHEALTHY'}, status {r['status_age_s']} s old, "
                     f"{r['events_total']} events, {r['gaps']} gaps, {r['reconnects']} reconnects, "
                     f"{r['disk_free_gb']} GB free")
    lines.append(f"kill switch: {'TRIPPED' if s['kill_switch_tripped'] else 'not present'} ({s['kill_switch_path']})")
    return "\n".join(lines)


def run_status(settings: Any, *, as_json: bool) -> int:
    now = datetime.now(UTC)
    s = collect_status(settings.data_dir / "journal.sqlite3", settings.data_dir / "recorder" / "status.json",
                       settings.kill_switch_path, now)
    print(json.dumps(s, indent=2, default=str) if as_json else format_status(s))
    return 0 if s["healthy"] else 1
