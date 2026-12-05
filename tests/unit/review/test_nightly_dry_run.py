"""Phase 6 dry run of the nightly loop.

1. A replay with a non-Jev arm (rule baseline, random) must be able to exercise the candidate path, but its output
   must be unmistakably NOT promotable (dryrun_ files, model_id "dryrun:<origin>", eligible False).
2. A constant p_dir (the rule baseline always says 0.92; an early Jev window can too) made the isotonic fit return one
   knot, which CalibrationArtifact rejects: the nightly crashed instead of reporting.
3. The trader loaded config/calibration.json without checking it belongs to the pinned model and question set, so a
   promoted dry-run (or stale-model) map would have been used silently.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from specs.schemas import QUESTION_SET_VERSION, CalibrationArtifact
from tests.conftest import T0, impl


def _seed(path: Path, n: int, origin: str, *, constant_p: float | None = None) -> None:
    jm = impl("src.common.journal")
    j = jm.Journal(path)
    j.start_sync()
    for i in range(n):
        as_of = T0 - timedelta(hours=n - i)
        p = constant_p if constant_p is not None else 0.55 + 0.4 * (i % 10) / 10
        win = (i % 3) != 0
        j.record_outcome(decision_id=impl("src.common.ids").decision_id_for("BTC", as_of), symbol="BTC",
                         as_of_ts=as_of, side="long", p_dir=p, regime="trending", label=int(win),
                         r_multiple=1.6 if win else -1.0, origin=origin)
    j.close_sync()


def _run(tmp_path: Path, origin: str, **seed_kw):
    nightly = impl("src.review.nightly_postmortem")
    journal = tmp_path / "journal.sqlite3"
    _seed(journal, 40, origin, **seed_kw)
    (tmp_path / "c").mkdir()
    (tmp_path / "r").mkdir()
    return nightly.run_nightly(journal, day=T0.date(), candidates_dir=tmp_path / "c", reports_dir=tmp_path / "r",
                               model_id="jev-1.14.0", now=T0, origin=origin)


def test_dry_run_on_a_baseline_arm_writes_clearly_non_promotable_candidates(tmp_path: Path) -> None:
    res = _run(tmp_path, "shadow:rule_baseline")
    assert res.n_outcomes == 40 and res.brier_overall is not None
    assert res.calibration_candidate.name.startswith("dryrun_") and res.proposal.name.startswith("dryrun_")
    art = CalibrationArtifact.model_validate_json(res.calibration_candidate.read_text(encoding="utf-8"))
    assert art.model_id == "dryrun:shadow:rule_baseline"
    prop = json.loads(res.proposal.read_text(encoding="utf-8"))
    assert prop["dry_run"] is True and prop["calibration"]["eligible_for_promotion"] is False
    assert "DRY RUN" in res.report.read_text(encoding="utf-8")


def test_constant_probability_still_yields_a_valid_artifact(tmp_path: Path) -> None:
    res = _run(tmp_path, "shadow:rule_baseline", constant_p=0.92)
    art = CalibrationArtifact.model_validate_json(res.calibration_candidate.read_text(encoding="utf-8"))
    assert len(art.x_knots) >= 2 and set(art.x_knots) == {0.92}


def test_trader_refuses_a_calibration_for_another_model_or_question_set() -> None:
    cal, errors = impl("src.risk.calibration"), impl("src.common.errors")
    base = dict(question_set_version=QUESTION_SET_VERSION, fitted_ts=T0, fit_window_start=T0 - timedelta(days=30),
                fit_window_end=T0, n_total=400, n_by_regime={}, x_knots=[0.5, 0.9], y_knots=[0.45, 0.6])
    cal.Calibrator(CalibrationArtifact(model_id="jev-1.14.0", **base)).assert_matches("jev-1.14.0",
                                                                                      QUESTION_SET_VERSION)
    cal.Calibrator(None).assert_matches("jev-1.14.0", QUESTION_SET_VERSION)          # cold start is fine
    with pytest.raises(errors.ConfigError, match="dryrun"):
        cal.Calibrator(CalibrationArtifact(model_id="dryrun:shadow:rule_baseline", **base)).assert_matches(
            "jev-1.14.0", QUESTION_SET_VERSION)
    with pytest.raises(errors.ConfigError, match="question set"):
        cal.Calibrator(CalibrationArtifact(model_id="jev-1.14.0", **{**base, "question_set_version": "qset/0"})
                       ).assert_matches("jev-1.14.0", QUESTION_SET_VERSION)
