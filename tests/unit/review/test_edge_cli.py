"""Gate 4a edge report CLI (src/review/edge_cli.py).

It must (1) produce the report from recorded-format events, (2) never claim a GO: thin samples are INSUFFICIENT
SAMPLE, and a missing Jev arm is NO JEV ARM, (3) write only to its report and replay paths, never config/.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from tests.conftest import impl


@pytest.fixture(scope="module")
def events(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from tests.replay.make_fixture import generate

    out = tmp_path_factory.mktemp("edge_events")
    generate(out, hours=9.0, seed=11)
    return out


def _tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(root)).encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def test_cli_writes_report_and_never_touches_config(tmp_path: Path, events: Path) -> None:
    cli, cfg = impl("src.review.edge_cli"), impl("src.common.config")
    config_dir = cfg.project_root() / "config"
    before = _tree_digest(config_dir)
    out, replays = tmp_path / "reports" / "04a_edge_eval.md", tmp_path / "replays"
    rc = cli.main([str(events), "--profiles", "uk_spot_market", "--arms", "random,rule_baseline",
                   "--out", str(out), "--replays-dir", str(replays)])
    assert rc == 0
    text = out.read_text(encoding="utf-8")
    assert "# Gate 4a: edge evaluation" in text
    assert "| random/uk_spot_market |" in text and "| rule_baseline/uk_spot_market |" in text
    assert f"**Verdict: {cli.NO_JEV}**" in text           # no cache arm → no judgement possible
    assert "Verdict: GO" not in text
    journals = sorted(p.name for p in replays.rglob("*.sqlite3"))
    assert journals == ["random_uk_spot_market.sqlite3", "rule_baseline_uk_spot_market.sqlite3"]
    assert _tree_digest(config_dir) == before
    assert not out.with_name(out.name + ".tmp").exists()


def test_journal_rates_read_the_replay_journal(tmp_path: Path, events: Path) -> None:
    cli = impl("src.review.edge_cli")
    replays = tmp_path / "replays"
    cli.main([str(events), "--profiles", "uk_spot_market", "--arms", "rule_baseline",
              "--out", str(tmp_path / "r.md"), "--replays-dir", str(replays)])
    (journal,) = list(replays.rglob("*.sqlite3"))
    r = cli.journal_rates(journal)
    assert r.decisions > 0
    assert 0 <= r.gate_passed <= r.decisions and 0 <= r.abstained <= r.decisions
    assert r.gate_pass_rate is not None and 0.0 <= r.gate_pass_rate <= 1.0


def _report(*arms: tuple[str, int]):
    ee = impl("src.review.edge_eval")
    return ee.EdgeReport(arms=tuple(ee.ArmStats(key=k, n_trades=n, mean_pnl=1.0, ci95=(0.5, 1.5),
                                                final_equity=10_000.0) for k, n in arms))


def test_verdict_never_says_go() -> None:
    cli = impl("src.review.edge_cli")
    thin = _report(("jev-cache/uk_spot_market", 99), ("rule_baseline/uk_spot_market", 500))
    assert cli.verdict(thin, min_trades=100) == cli.INSUFFICIENT
    assert cli.verdict(_report(("rule_baseline/uk_spot_market", 500)), min_trades=100) == cli.NO_JEV
    full = _report(("jev-cache/uk_spot_market", 100), ("rule_baseline/uk_spot_market", 100))
    assert cli.verdict(full, min_trades=100) == cli.OPERATOR


def test_rejects_missing_cache_and_unknown_inputs(tmp_path: Path, events: Path) -> None:
    cli = impl("src.review.edge_cli")
    common = ["--out", str(tmp_path / "r.md"), "--replays-dir", str(tmp_path / "rp")]
    with pytest.raises(SystemExit) as e:
        cli.main([str(events), "--arms", "jev-cache", "--cache", str(tmp_path / "absent.sqlite3"), *common])
    assert e.value.code == 2 and not (tmp_path / "absent.sqlite3").exists()
    with pytest.raises(SystemExit):
        cli.main([str(events), "--profiles", "no_such_profile", *common])
    with pytest.raises(SystemExit):
        cli.main([str(events), "--arms", "oracle", *common])
    with pytest.raises(SystemExit):
        cli.main([str(tmp_path / "empty"), *common])
    assert not (tmp_path / "r.md").exists()
