"""W0b hypothetical cost sweep (specs/07_w0b_cost_sweep.md). Hypothetical costs are what-if inputs, never venue data."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import impl
from tests.unit.backtest.test_structure_cli import _args, data  # noqa: F401  (fixture reuse)
from tests.unit.backtest.test_structure_metrics import _cost, _walk


def test_hypothetical_cases_split_evenly_and_flagged() -> None:
    sg = impl("src.backtest.structure_grid")
    a, b = sg.hypothetical_cases([20, 60])
    assert (a.name, a.entry_bp, a.tp_exit_bp, a.stop_exit_bp, a.time_exit_bp, a.hypothetical) == (
        "hypo_rt20", 10.0, 10.0, 10.0, 10.0, True)
    assert (b.name, b.entry_bp, b.stop_exit_bp) == ("hypo_rt60", 30.0, 30.0)
    assert not a.sensitivity and not a.reference_only
    for bad in ([0], [-5], [501]):
        with pytest.raises(ValueError):
            sg.hypothetical_cases(bad)


@pytest.fixture(scope="module")
def sweep():
    sg = impl("src.backtest.structure_grid")
    bars = {"BTC": _walk("BTC", 6000, 1), "ETH": _walk("ETH", 6000, 2)}
    cells = sg.make_cells(stops_bp=(50, 200), ratios=(2.0,), horizons=(12, 48))
    costs = [_cost("toy_market", 81, 81, 81, 81)] + sg.hypothetical_cases([10, 200])
    return sg, sg.run_grid(bars, cells, costs, stride=6, seed=0)


def test_sweep_section_rows_and_best_cell(sweep) -> None:
    sg, g = sweep
    md = sg.render_markdown(g, {"symbols": "x", "months": "x", "bars": 1, "gaps": 0, "digest": "x", "stride": 6})
    assert "## Cost sweep (hypothetical, long side, pooled)" in md
    section = md.split("## Cost sweep")[1].split("\n## ")[0]
    for rt in (10, 200):
        pooled = [r for r in g.results if r.symbol == "ALL" and r.cost == f"hypo_rt{rt}" and r.cell.side == "long"]
        best = min(pooled, key=lambda r: (r.lift_needed, r.cell))
        line = next(x for x in section.splitlines() if x.startswith(f"| {rt} |"))
        assert f"{best.lift_needed * 100:+.1f}" in line and best.verdict in line
    assert section.index("| 10 |") < section.index("| 200 |")          # numeric order, not lexical
    cands = [r for r in g.results if r.symbol == "ALL" and r.cell.side == "long" and r.verdict == "CANDIDATE"
             and r.cost.startswith("hypo_rt")]
    if cands:
        top = max(int(r.cost[len("hypo_rt"):]) for r in cands)
        assert f"Highest swept round trip with a long CANDIDATE: {top} bp" in section
    else:
        assert "Highest swept round trip with a long CANDIDATE: none in the swept range" in section


def test_hypothetical_labels_and_csv_column(sweep) -> None:
    sg, g = sweep
    md = sg.render_markdown(g, {"symbols": "x", "months": "x", "bars": 1, "gaps": 0, "digest": "x", "stride": 6})
    assert "### hypo_rt10 — HYPOTHETICAL (not venue data)" in md
    assert "not fees of any venue" in md
    lines = sg.render_csv(g).splitlines()
    cols = lines[0].split(",")
    i, j = cols.index("hypothetical"), cols.index("cost")
    for row in lines[1:]:
        f = row.split(",")
        assert (f[i] == "true") == f[j].startswith("hypo_rt")


def test_no_sweep_section_without_hypothetical_costs() -> None:
    sg = impl("src.backtest.structure_grid")
    g = sg.run_grid({"BTC": _walk("BTC", 2000, 1)}, sg.make_cells(stops_bp=(50,), ratios=(2.0,), horizons=(12,)),
                    [_cost("toy", 6, 6, 6, 6)], stride=6)
    md = sg.render_markdown(g, {"symbols": "x", "months": "x", "bars": 1, "gaps": 0, "digest": "x", "stride": 6})
    assert "Cost sweep" not in md and "HYPOTHETICAL" not in md


def test_cli_flag(tmp_path: Path, data: Path) -> None:  # noqa: F811
    cli = impl("src.backtest.structure_cli")
    assert cli.main(_args(data, tmp_path / "r1", "--hypothetical-rt-bp", "20,abc")) == 2
    assert cli.main(_args(data, tmp_path / "r1", "--hypothetical-rt-bp", "0")) == 2
    assert cli.main(_args(data, tmp_path / "r2", "--hypothetical-rt-bp", "20")) == 0
    assert "hypo_rt20" in next((tmp_path / "r2").glob("*.csv")).read_text(encoding="utf-8")
    assert cli.main(_args(data, tmp_path / "r3")) == 0
    assert "hypo_rt" not in next((tmp_path / "r3").glob("*.csv")).read_text(encoding="utf-8")
