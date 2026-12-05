"""RED: overnight review — Brier calibration and the candidates/ write guard (CLAUDE.md "Safe Self-Improvement")."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import impl


def test_brier_score_hand_computed() -> None:
    b = impl("src.review.brier")
    # ((0.9-1)^2 + (0.2-0)^2 + (0.6-1)^2 + (0.5-0)^2) / 4 = (0.01+0.04+0.16+0.25)/4
    assert b.brier_score([0.9, 0.2, 0.6, 0.5], [1, 0, 1, 0]) == pytest.approx(0.115)


def test_brier_by_group() -> None:
    b = impl("src.review.brier")
    out = b.brier_by([1.0, 0.0, 0.5, 0.5], [1, 0, 1, 0], ["trending", "trending", "high_vol", "high_vol"])
    assert out == pytest.approx({"trending": 0.0, "high_vol": 0.25})


def test_brier_rejects_bad_inputs() -> None:
    b = impl("src.review.brier")
    with pytest.raises(ValueError):
        b.brier_score([0.5], [1, 0])
    with pytest.raises(ValueError):
        b.brier_score([1.2], [1])


def test_isotonic_fit_is_monotone() -> None:
    c = impl("src.review.calibrate_fit")
    m = c.fit_isotonic([0.1, 0.2, 0.3, 0.4], [1, 0, 0, 1])
    ys = [m(x) for x in (0.1, 0.2, 0.3, 0.4)]
    assert ys == sorted(ys)


def test_candidate_writes_stay_inside_candidates_dir(tmp_path: Path) -> None:
    cand = impl("src.review.candidates")
    d = tmp_path / "candidates"
    d.mkdir()
    p = cand.write_candidate("thresholds_2026-12-05.json", "{}", candidates_dir=d)
    assert p.parent == d and p.read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize("name", ["../config/risk.toml", "..\\specs\\schemas.py", "/etc/passwd", "C:/x.json",
                                  "sub/../../escape.json"])
def test_candidate_path_traversal_is_refused(tmp_path: Path, name: str) -> None:
    cand = impl("src.review.candidates")
    d = tmp_path / "candidates"
    d.mkdir()
    with pytest.raises(ValueError):
        cand.write_candidate(name, "{}", candidates_dir=d)


def test_candidate_never_overwrites_an_existing_proposal(tmp_path: Path) -> None:
    cand = impl("src.review.candidates")
    d = tmp_path / "candidates"
    d.mkdir()
    cand.write_candidate("a.json", "1", candidates_dir=d)
    with pytest.raises(FileExistsError):
        cand.write_candidate("a.json", "2", candidates_dir=d)
