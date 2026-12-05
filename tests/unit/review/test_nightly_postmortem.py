"""Overnight review (CLAUDE.md "Safe Self-Improvement"): Brier by regime from journaled outcomes; proposals are
written ONLY to candidates/ (+ a report in reports/); live configs are never modified."""

from __future__ import annotations

import hashlib
import json
import random
from datetime import date, timedelta
from pathlib import Path

import pytest

from specs.schemas import CalibrationArtifact, RiskLimits
from tests.conftest import T0, impl, make_decision, make_raw

ROOT = Path(__file__).resolve().parents[3]


def _tree_digest(d: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(d.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(d).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def _seed_journal(path: Path, n: int, *, seed: int = 0):
    """Journal with n Jev decisions + shadow outcomes; label ~ Bernoulli(p_dir − 0.1) so the model is overconfident."""
    from specs.schemas import Direction, Regime

    jm, ids = impl("src.common.journal"), impl("src.common.ids")
    j = jm.Journal(path)
    j.start_sync()
    rng = random.Random(seed)
    regimes = [Regime.TRENDING, Regime.MEAN_REVERTING, Regime.HIGH_VOL]
    for i in range(n):
        as_of = T0 - timedelta(minutes=5 * (n - i))
        p = round(rng.uniform(0.5, 0.95), 2)
        rest = round((1 - p) / 2, 4)
        raw = make_raw({Direction.LONG: p, Direction.SHORT: rest, Direction.FLAT: 1 - p - rest})
        regime = regimes[i % 3]
        d = make_decision(raw=raw, decision_id=ids.decision_id_for("BTC", as_of), as_of_ts=as_of,
                          decision_ts=as_of + timedelta(seconds=1), regime=regime)
        j.write(d)
        label = int(rng.random() < p - 0.1)
        j.record_outcome(decision_id=d.decision_id, symbol="BTC", as_of_ts=as_of, side="long", p_dir=p,
                         regime=regime.value, label=label, r_multiple=1.6 if label else -1.0, origin="shadow:jev")
    j.close_sync()


def _run(tmp_path: Path, n: int):
    nightly = impl("src.review.nightly_postmortem")
    journal = tmp_path / "journal.sqlite3"
    _seed_journal(journal, n)
    cand, reports = tmp_path / "candidates", tmp_path / "reports"
    cand.mkdir()
    reports.mkdir()
    return nightly.run_nightly(journal, day=T0.date(), candidates_dir=cand, reports_dir=reports,
                               lookback_days=30, model_id="jev-1.14.0", now=T0)


def test_brier_is_computed_overall_and_per_regime(tmp_path: Path) -> None:
    res = _run(tmp_path, 120)
    assert res.n_outcomes == 120
    assert 0.0 < res.brier_overall < 1.0
    assert set(res.brier_by_regime) == {"trending", "mean_reverting", "high_vol"}


def test_calibration_candidate_is_a_valid_artifact_and_flagged_not_ready_below_min_n(tmp_path: Path) -> None:
    res = _run(tmp_path, 120)
    art = CalibrationArtifact.model_validate_json(res.calibration_candidate.read_text(encoding="utf-8"))
    assert art.n_total == 120 and art.model_id == "jev-1.14.0"
    assert all(a <= b for a, b in zip(art.y_knots, art.y_knots[1:]))           # isotonic
    proposal = json.loads(res.proposal.read_text(encoding="utf-8"))
    assert proposal["calibration"]["eligible_for_promotion"] is False           # n < 300
    assert proposal["requires"] == ["regression_tests", "operator_approval"]


def test_threshold_proposals_stay_inside_locked_validators(tmp_path: Path) -> None:
    res = _run(tmp_path, 400)
    proposal = json.loads(res.proposal.read_text(encoding="utf-8"))
    proposed = proposal["risk_limits"]["proposed"]
    RiskLimits(**proposed)                                                      # must not violate L8 locks
    assert proposed["confidence_gate"] >= 0.80


def test_nightly_writes_only_to_candidates_and_reports_and_never_touches_config(tmp_path: Path) -> None:
    before = _tree_digest(ROOT / "config")
    res = _run(tmp_path, 120)
    assert _tree_digest(ROOT / "config") == before
    for p in (res.calibration_candidate, res.proposal):
        assert p.parent == tmp_path / "candidates"
    assert res.report.parent == tmp_path / "reports" and res.report.read_text(encoding="utf-8").startswith("#")


def test_rerun_on_the_same_day_refuses_to_overwrite(tmp_path: Path) -> None:
    _run(tmp_path, 60)
    nightly = impl("src.review.nightly_postmortem")
    with pytest.raises(FileExistsError):
        nightly.run_nightly(tmp_path / "journal.sqlite3", day=T0.date(), candidates_dir=tmp_path / "candidates",
                            reports_dir=tmp_path / "reports", lookback_days=30, model_id="jev-1.14.0", now=T0)


def test_no_outcomes_produces_a_report_but_no_candidates(tmp_path: Path) -> None:
    nightly, jm = impl("src.review.nightly_postmortem"), impl("src.common.journal")
    j = jm.Journal(tmp_path / "empty.sqlite3")
    j.start_sync()
    j.close_sync()
    (tmp_path / "c").mkdir()
    (tmp_path / "r").mkdir()
    res = nightly.run_nightly(tmp_path / "empty.sqlite3", day=date(2026, 12, 1), candidates_dir=tmp_path / "c",
                              reports_dir=tmp_path / "r", lookback_days=30, model_id="jev-1.14.0", now=T0)
    assert res.n_outcomes == 0 and res.calibration_candidate is None and res.proposal is None
    assert list((tmp_path / "c").iterdir()) == []


def test_reliability_bins_and_edge_bootstrap() -> None:
    brier, edge = impl("src.review.brier"), impl("src.review.edge_eval")
    bins = brier.reliability_bins([0.05, 0.15, 0.95, 0.91], [0, 0, 1, 1], n_bins=10)
    assert sum(b.n for b in bins) == 4 and bins[-1].freq == 1.0
    lo, hi = edge.bootstrap_mean_ci([1.0, -1.0, 1.0, 1.0, -1.0, 1.0], n_boot=500, seed=0)
    assert lo <= 1 / 3 <= hi
