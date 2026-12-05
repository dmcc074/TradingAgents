"""Overnight post-mortem (CLAUDE.md "Safe Self-Improvement"; spec 01 §2.4).

Reads the trader's journal (never writes to it), then:
1. Brier score of Jev's directional probability vs. realised bracket outcome: overall, per regime, per origin.
2. Fits an isotonic calibration map (pooled + per regime with enough data) → a CalibrationArtifact CANDIDATE.
3. Proposes risk-threshold changes (confidence gate) from realised expectancy, validated against the locked
   RiskLimits validators.

Overfitting guards (Phase 5): labels overlap (a decision every 5 min, a 1 h bracket horizon), so every statistic that
drives a proposal uses INDEPENDENT outcomes (one per symbol per horizon). Both proposals are judged OUT OF SAMPLE on a
chronological holdout (the last 30 %): a calibration map is promotable only if it beats the raw probabilities there,
and a confidence gate is proposed only if its training lower confidence bound on mean R is > 0 AND the holdout
confirms a positive mean R.
4. Writes everything to candidates/ (proposals) and reports/ (markdown) through guarded, create-only writers.

It NEVER modifies config/ or any live artefact. Promotion is manual: run the regression suite, then the operator
copies an approved candidate into config/.

    python -m src.review.nightly_postmortem [--journal data/journal.sqlite3] [--day YYYY-MM-DD]

Dry run on a replay journal of a non-Jev arm (exercises the candidate path; output is NEVER promotable: dryrun_*
files, model_id "dryrun:<origin>", which the trader refuses to load):

    python -m src.review.nightly_postmortem --journal data/replays/X.sqlite3 --origin shadow:rule_baseline         --candidates-dir data/dryrun/candidates --reports-dir data/dryrun/reports
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from pydantic import ValidationError

from specs.schemas import DECISION_INTERVAL_S, QUESTION_SET_VERSION, CalibrationArtifact, Regime, RiskLimits, StrategyConfig
from src.common.config import project_root
from src.common.journal import Journal, iso
from src.review.analyzer import analyze_day
from src.review.brier import brier_by, brier_score, reliability_bins
from src.review.calibrate_fit import fit_isotonic
from src.review.candidates import write_candidate, write_report

UTC = timezone.utc
JEV_ORIGIN = "shadow:jev"
MIN_REGIME_N = 50                 # [DEFAULT] per-regime map only with at least this many outcomes
MIN_THRESHOLD_N = 30              # [DEFAULT] evidence needed before proposing a confidence gate
GATE_GRID = (0.80, 0.82, 0.84, 0.86, 0.88, 0.90, 0.92, 0.94)
LABEL_HORIZON_S = StrategyConfig().horizon_bars * DECISION_INTERVAL_S   # bracket labels overlap within this
HOLDOUT_FRAC = 0.30               # chronological out-of-sample tail
MIN_HOLDOUT_N = 50                # [DEFAULT] independent holdout outcomes needed to judge a calibration map
MIN_HOLDOUT_THRESHOLD_N = 15      # [DEFAULT] independent holdout outcomes needed to confirm a gate
LCB_Z = 2.0                       # training lower confidence bound: mean R − z·SE


@dataclass(frozen=True)
class Outcome:
    decision_id: str
    as_of_ts: str
    p_dir: float
    regime: str
    label: int
    r_multiple: float
    origin: str
    confidence: float | None
    symbol: str = ""


@dataclass(frozen=True)
class NightlyResult:
    day: date
    n_outcomes: int
    brier_overall: float | None
    brier_by_regime: dict[str, float]
    brier_by_origin: dict[str, float]
    calibration_candidate: Path | None
    proposal: Path | None
    report: Path


def _load(journal_path: Path, start: datetime, end: datetime) -> list[Outcome]:
    j = Journal(journal_path, readonly=True)
    j.start_sync()
    try:
        rows = j.rows(
            "SELECT o.decision_id, o.as_of_ts, o.p_dir, o.regime, o.label, o.r_multiple, o.origin, d.confidence, "
            "o.symbol "
            "FROM outcomes o LEFT JOIN decisions d ON d.decision_id = o.decision_id "
            "WHERE o.as_of_ts >= ? AND o.as_of_ts < ? ORDER BY o.as_of_ts, o.decision_id", (iso(start), iso(end)))
    finally:
        j.close_sync()
    return [Outcome(*r) for r in rows]


def independent(outcomes: list[Outcome], horizon_s: int = LABEL_HORIZON_S) -> list[Outcome]:
    """Keep one outcome per symbol per label horizon (chronological), so no two kept labels share price path."""
    kept: list[Outcome] = []
    last: dict[str, datetime] = {}
    for o in sorted(outcomes, key=lambda o: (o.as_of_ts, o.symbol, o.decision_id)):
        ts = datetime.fromisoformat(o.as_of_ts)
        prev = last.get(o.symbol)
        if prev is None or (ts - prev).total_seconds() >= horizon_s:
            kept.append(o)
            last[o.symbol] = ts
    return kept


def _split(outcomes: list[Outcome]) -> tuple[list[Outcome], list[Outcome]]:
    """Chronological train / holdout split (no shuffling: the holdout is strictly later)."""
    ordered = sorted(outcomes, key=lambda o: (o.as_of_ts, o.symbol, o.decision_id))
    cut = int(round(len(ordered) * (1 - HOLDOUT_FRAC)))
    return ordered[:cut], ordered[cut:]


def _r_stats(sub: list[Outcome]) -> dict:
    if not sub:
        return {"n": 0, "mean_r": None, "lcb_r": None, "win_rate": None}
    rs = [o.r_multiple for o in sub]
    mean = statistics.fmean(rs)
    se = statistics.stdev(rs) / len(rs) ** 0.5 if len(rs) >= 2 else float("inf")
    return {"n": len(rs), "mean_r": round(mean, 4), "lcb_r": round(mean - LCB_Z * se, 4) if se != float("inf") else None,
            "win_rate": round(statistics.fmean(o.label for o in sub), 4)}


def _calibration(jev: list[Outcome], model_id: str, start: datetime, end: datetime, now: datetime,
                 limits: RiskLimits) -> tuple[CalibrationArtifact, dict]:
    pooled = fit_isotonic([o.p_dir for o in jev], [o.label for o in jev])
    by_reg: dict[str, list[Outcome]] = defaultdict(list)
    for o in jev:
        by_reg[o.regime].append(o)
    by_regime, n_by_regime = {}, {}
    for reg in Regime:
        sub = by_reg.get(reg.value, [])
        n_by_regime[reg] = len(sub)
        if len(sub) >= MIN_REGIME_N:
            m = fit_isotonic([o.p_dir for o in sub], [o.label for o in sub])
            by_regime[reg] = (list(m.xs), list(m.ys))
    art = CalibrationArtifact(model_id=model_id, question_set_version=QUESTION_SET_VERSION, fitted_ts=now,
                              fit_window_start=start, fit_window_end=end, n_total=len(jev), n_by_regime=n_by_regime,
                              x_knots=list(pooled.xs), y_knots=list(pooled.ys), by_regime=by_regime)
    fitted = [pooled(o.p_dir) for o in jev]
    indep = independent(jev)
    train, hold = _split(jev)
    hold_ind = independent(hold)
    raw_h = cal_h = None
    if train and hold_ind:
        m_train = fit_isotonic([o.p_dir for o in train], [o.label for o in train])
        raw_h = round(brier_score([o.p_dir for o in hold_ind], [o.label for o in hold_ind]), 6)
        cal_h = round(brier_score([m_train(o.p_dir) for o in hold_ind], [o.label for o in hold_ind]), 6)
    eligible = (len(indep) >= limits.calibration_min_n and len(hold_ind) >= MIN_HOLDOUT_N
                and raw_h is not None and cal_h is not None and cal_h < raw_h)
    meta = {
        "n_total": len(jev),
        "n_independent": len(indep),
        "n_holdout_independent": len(hold_ind),
        "eligible_for_promotion": eligible,
        "min_n_required": limits.calibration_min_n,
        "brier_raw": round(brier_score([o.p_dir for o in jev], [o.label for o in jev]), 6),
        "brier_calibrated_in_sample": round(brier_score(fitted, [o.label for o in jev]), 6),
        "brier_raw_holdout": raw_h,
        "brier_calibrated_holdout": cal_h,
        "note": ("eligibility needs ≥ min_n INDEPENDENT outcomes (one per symbol per horizon) and a map fitted on the "
                 "first 70 % that beats the raw probabilities on the last 30 %; the candidate is refitted on the full "
                 "window. The in-sample Brier is optimistic and is not used for eligibility."),
    }
    return art, meta


def _threshold_proposal(jev: list[Outcome], limits: RiskLimits) -> dict:
    current = limits.model_dump(mode="json")
    train, hold = _split(independent(jev))
    evidence = []
    chosen = None
    for t in GATE_GRID:
        tr = _r_stats([o for o in train if o.confidence is not None and o.confidence > t])
        ho = _r_stats([o for o in hold if o.confidence is not None and o.confidence > t])
        evidence.append({"confidence_gate": t, "train": tr, "holdout": ho})
        if chosen is None and tr["n"] >= MIN_THRESHOLD_N and tr["lcb_r"] is not None and tr["lcb_r"] > 0:
            chosen = (t, ho)
    proposed = dict(current)
    reason = (f"no gate has n ≥ {MIN_THRESHOLD_N} independent training outcomes with mean R − {LCB_Z:g}·SE > 0: "
              "keep the current gate")
    if chosen is not None:
        t, ho = chosen
        confirmed = ho["n"] >= MIN_HOLDOUT_THRESHOLD_N and ho["mean_r"] is not None and ho["mean_r"] > 0
        if not confirmed:
            reason = (f"gate {t} passed on training data but the holdout did not confirm it "
                      f"(n {ho['n']}, mean R {ho['mean_r']}): keep the current gate")
        elif t != limits.confidence_gate:
            proposed["confidence_gate"] = t
            reason = (f"lowest gate with training mean R − {LCB_Z:g}·SE > 0 (independent outcomes) and a positive "
                      f"holdout mean R; {len(GATE_GRID)} gates were tried, so treat as a hypothesis to re-test")
        else:
            reason = "the current gate is already the lowest gate that passes training and holdout"
    try:
        RiskLimits(**proposed)                         # must satisfy every locked L8 validator
    except ValidationError as exc:
        proposed, reason = dict(current), f"proposal rejected by validators: {exc.errors()[0]['msg']}"
    changes = {k: {"from": current[k], "to": v} for k, v in proposed.items() if current[k] != v}
    return {"current": current, "proposed": proposed, "changes": changes, "reason": reason, "evidence": evidence}


def _report_md(day: date, n: int, overall: float | None, by_regime: dict, by_origin: dict, bins: list, session,
               cal_meta: dict | None, proposal: dict | None, files: list[Path], dry_origin: str | None = None) -> str:
    lines = [f"# Nightly post-mortem — {day.isoformat()}" + (f" (DRY RUN — origin {dry_origin})" if dry_origin else ""),
             "",
             *([f"> **DRY RUN.** Outcomes come from `{dry_origin}`, not Jev. Candidates are written as `dryrun_*`, "
                "carry `model_id: dryrun:...` and are NOT promotable (the trader refuses them).", ""]
               if dry_origin else []),
             "Generated by `src/review/nightly_postmortem.py`. **Nothing in config/ was changed.** "
             "Candidates need the regression suite and operator approval before promotion.", "",
             "## Calibration (Brier, lower is better)", "",
             f"- {'Dry-run (' + dry_origin + ')' if dry_origin else 'Jev'} outcomes in window: **{n}**",
             f"- Brier overall: **{overall:.4f}**" if overall is not None else "- Brier overall: n/a (no outcomes)"]
    for k, v in sorted(by_regime.items()):
        lines.append(f"- Brier `{k}`: {v:.4f}")
    for k, v in sorted(by_origin.items()):
        lines.append(f"- Brier by origin `{k}`: {v:.4f}")
    if bins:
        lines += ["", "| p bin | n | mean p | realised |", "|---|---|---|---|"]
        for b in bins:
            if b.n:
                lines.append(f"| {b.lo:.1f}–{b.hi:.1f} | {b.n} | {b.mean_p:.3f} | {b.freq:.3f} |")
    lines += ["", "## Session", "",
              f"- snapshots {session.snapshots}, wake-ups {session.wakes}",
              f"- decisions by source: {session.decisions_by_source}",
              f"- abstentions: {session.abstentions}; fallbacks: {session.fallbacks}",
              f"- gate outcomes: {session.gate_reasons}",
              f"- mean direction disagreement: {session.mean_direction_disagreement}",
              f"- fills {session.fills}, fees {session.fees:.4f}; escalations {session.escalations}"]
    if cal_meta is not None:
        lines += ["", "## Calibration candidate", "", "```json", json.dumps(cal_meta, indent=2), "```"]
    if proposal is not None:
        lines += ["", "## Threshold proposal", "", f"- {proposal['reason']}",
                  f"- changes: `{json.dumps(proposal['changes'])}`"]
    if files:
        lines += ["", "## Files written", ""] + [f"- `{p.name}`" for p in files]
    return "\n".join(lines) + "\n"


def run_nightly(journal_path: Path, *, day: date, candidates_dir: Path, reports_dir: Path, lookback_days: int = 30,
                model_id: str, now: datetime, limits: RiskLimits | None = None,
                origin: str = JEV_ORIGIN) -> NightlyResult:
    limits = limits or RiskLimits()
    dry = origin != JEV_ORIGIN
    prefix = "dryrun_" if dry else ""
    end = datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(days=1)
    start = end - timedelta(days=lookback_days)
    outcomes = _load(Path(journal_path), start, end)
    jev = [o for o in outcomes if o.origin == origin]
    overall = brier_score([o.p_dir for o in jev], [o.label for o in jev]) if jev else None
    by_regime = brier_by([o.p_dir for o in jev], [o.label for o in jev], [o.regime for o in jev]) if jev else {}
    by_origin = (brier_by([o.p_dir for o in outcomes], [o.label for o in outcomes], [o.origin for o in outcomes])
                 if outcomes else {})
    bins = reliability_bins([o.p_dir for o in jev], [o.label for o in jev]) if jev else []
    session = analyze_day(Path(journal_path), day)
    cal_path = prop_path = None
    cal_meta = proposal = None
    written: list[Path] = []
    if jev:
        art, cal_meta = _calibration(jev, f"dryrun:{origin}" if dry else model_id, start, end, now, limits)
        if dry:
            cal_meta["eligible_for_promotion"] = False
        cal_name = f"{prefix}calibration_{day.isoformat()}.json"
        proposal = _threshold_proposal(jev, limits)
        payload = {
            "generated_ts": now.isoformat(), "window": [start.isoformat(), end.isoformat()],
            "model_id": model_id, "question_set_version": QUESTION_SET_VERSION,
            "requires": ["regression_tests", "operator_approval"],
            "dry_run": dry, "origin": origin,
            "calibration": {"file": cal_name, **cal_meta},
            "risk_limits": proposal,
            "note": "Proposal only. Never applied automatically; config/ is untouched by the review loop.",
        }
        cal_path = write_candidate(cal_name, art.model_dump_json(indent=2), candidates_dir=candidates_dir)
        prop_path = write_candidate(f"{prefix}proposal_{day.isoformat()}.json", json.dumps(payload, indent=2),
                                    candidates_dir=candidates_dir)
        written = [cal_path, prop_path]
    report = write_report(f"{prefix}nightly_{day.isoformat()}.md",
                          _report_md(day, len(jev), overall, by_regime, by_origin, bins, session, cal_meta, proposal,
                                     written, dry_origin=origin if dry else None), reports_dir=reports_dir)
    return NightlyResult(day=day, n_outcomes=len(jev), brier_overall=overall, brier_by_regime=by_regime,
                         brier_by_origin=by_origin, calibration_candidate=cal_path, proposal=prop_path, report=report)


def main(argv: list[str] | None = None) -> int:
    root = project_root()
    ap = argparse.ArgumentParser(prog="python -m src.review.nightly_postmortem", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--journal", type=Path, default=root / "data" / "journal.sqlite3")
    ap.add_argument("--day", type=date.fromisoformat, default=None, help="UTC day to review (default: yesterday)")
    ap.add_argument("--lookback-days", type=int, default=30)
    ap.add_argument("--model-id", default="jev-1.14.0")
    ap.add_argument("--origin", default=JEV_ORIGIN,
                    help="outcome origin to review; anything but shadow:jev is a non-promotable DRY RUN")
    ap.add_argument("--candidates-dir", type=Path, default=root / "candidates")
    ap.add_argument("--reports-dir", type=Path, default=root / "reports")
    a = ap.parse_args(argv)
    now = datetime.now(UTC)
    day = a.day or (now - timedelta(days=1)).date()
    if not a.journal.is_file():
        print(f"journal not found: {a.journal}")
        return 2
    for d in (a.candidates_dir, a.reports_dir):
        d.mkdir(parents=True, exist_ok=True)
    res = run_nightly(a.journal, day=day, candidates_dir=a.candidates_dir, reports_dir=a.reports_dir,
                      lookback_days=a.lookback_days, model_id=a.model_id, now=now, origin=a.origin)
    who = "Jev" if a.origin == JEV_ORIGIN else f"DRY RUN ({a.origin}, not promotable)"
    print(f"nightly {res.day}: {res.n_outcomes} {who} outcomes, Brier {res.brier_overall}; report {res.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
