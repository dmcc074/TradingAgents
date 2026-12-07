"""W0 cost cases (specs/05_w0_structure_grid.md §3, T3): derived from config/cost_profiles.toml, never invented."""

from __future__ import annotations

import re
from pathlib import Path

from tests.conftest import impl

ROOT = Path(__file__).resolve().parents[3]


def _cases():
    costs, sg = impl("src.execution.costs"), impl("src.backtest.structure_grid")
    return {c.name: c for c in sg.cost_cases(costs.load_cost_profiles(ROOT / "config" / "cost_profiles.toml"))}


def test_cost_cases_per_leg_from_profiles() -> None:
    cases = _cases()
    assert set(cases) == {"uk_spot_market", "uk_spot_limit", "uk_spot_limit+maker_tp", "perps"}
    m = cases["uk_spot_market"]          # taker 80 + slip 1 on every leg
    assert (m.entry_bp, m.tp_exit_bp, m.stop_exit_bp, m.time_exit_bp, m.sensitivity) == (81.0, 81.0, 81.0, 81.0, False)
    lim = cases["uk_spot_limit"]         # maker entry 40 + 1, taker exits
    assert (lim.entry_bp, lim.tp_exit_bp, lim.stop_exit_bp, lim.time_exit_bp, lim.sensitivity) == (
        41.0, 81.0, 81.0, 81.0, False)
    mtp = cases["uk_spot_limit+maker_tp"]
    assert (mtp.entry_bp, mtp.tp_exit_bp, mtp.stop_exit_bp, mtp.time_exit_bp, mtp.sensitivity) == (
        41.0, 41.0, 81.0, 81.0, True)
    p = cases["perps"]
    assert (p.entry_bp, p.tp_exit_bp, p.stop_exit_bp, p.time_exit_bp) == (6.0, 6.0, 6.0, 6.0)
    assert p.reference_only is True and m.reference_only is False


def test_no_fee_numbers_hardcoded_in_module() -> None:
    impl("src.backtest.structure_grid")
    src = (ROOT / "src" / "backtest" / "structure_grid.py").read_text(encoding="utf-8")
    for fee in ("80.0", "40.0", "5.0", "2.0"):
        assert not re.search(rf"(?<![\w.]){re.escape(fee)}(?![\w])", src.split("# --- grid defaults")[0]), fee
