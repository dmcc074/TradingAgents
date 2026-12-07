"""Daily digest (src/ops/digest.py; specs/09 G1-G4, specs/10 T4).

Every figure comes from the dashboard's read-only snapshot (the same numbers the operator sees on the page) plus a
30-day ECE; nothing is invented, missing data renders as "n/a (why)", the body stays under ntfy's 4 KiB message
limit, and the digest is sent at most once per UTC day.
"""

from __future__ import annotations

import ast
import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from tests.conftest import impl
from tests.test_dashboard import (  # noqa: F401  (pytest fixtures are used by name)
    ENV, NOW, START, make_reader, night, open_journal, populated, root, save_state, write_recorder_status,
)

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "tk_digesttokenvalue000000000000"


def dg():
    return impl("src.ops.digest")


def add_outcomes(root: Path) -> None:
    """Jev: (0.8,1) (0.6,0) → Brier (0.04+0.36)/2 = 0.2; one 10-bin ECE: bins .8→|.8−1|, .6→|.6−0| → (0.2+0.6)/2 = 0.4.
    A baseline outcome and a 45-day-old Jev outcome are outside the window and must be ignored."""
    j = open_journal(root)
    for p, label, origin, age in ((0.8, 1, "shadow:jev", 1), (0.6, 0, "shadow:jev", 1),
                                  (0.9, 0, "shadow:rule_baseline", 1), (0.0, 1, "shadow:jev", 45)):
        j.record_outcome(decision_id=uuid4(), symbol="BTC", as_of_ts=NOW - timedelta(days=age), side="long",
                         p_dir=p, regime="trending", label=label, r_multiple=0.0, origin=origin)
    j.close_sync()


def body(root: Path, candidates: Path | None = None) -> str:
    d = dg()
    inputs = d.collect(make_reader(root), candidates_dir=candidates or root / "candidates")
    return d.render(inputs)


# ---------------------------------------------------------------- content
def test_render_has_every_section_with_exact_figures(night: dict[str, Any]) -> None:
    root = night["root"]
    j = open_journal(root)
    save_state(j, cash=START - 50.0 - 0.05 * 50_000 * 0.008 - 0.05 * 49_000 * 0.008, hwm=START)
    j.close_sync()
    write_recorder_status(root)
    add_outcomes(root)
    cand = root / "candidates"
    cand.mkdir()
    (cand / "calibration_2026-12-04.json").write_text("{}", encoding="utf-8")
    text = body(root, cand)
    for section in ("ACCOUNT", "TRADING (24 h)", "PIPELINE (24 h)", "CALIBRATION (30 d)", "EDGE MONITOR",
                    "RECORDER"):
        assert f"\n{section}\n" in text, section
    assert text.startswith("TradingAgents daily 2026-12-05 (PAPER)\n")
    assert "equity 9,910.40 · total -89.60 (-0.90%) · today -89.60" in text     # 10 000 − 50 − 20 − 19.60
    assert "drawdown 0.90% · tier none (halt at 15%)" in text
    assert "kill switch: clear" in text
    assert "trader: PAPER_RUNNING" in text
    assert "1 trade · 0W/1L · net -89.60 · fees 39.60" in text
    assert "wake checks 7 · wakes 3" in text
    assert "decisions 4 (Jev 3, fallback 1)" in text
    assert "gates passed 1 of 3 (33%)" in text               # fallback (HOLD) is not a gated Jev decision
    assert "confidence ≤ 0.80 ×1" in text and "escalated 1" in text
    assert "Brier 0.2000 (n 2)" in text and "ECE 0.4000 (n 2)" in text
    assert "nightly 2026-12-04: calibration candidate yes · threshold proposal no" in text
    assert "not built (W3)" in text
    assert "healthy · gaps 0 · reconnects 1 · disk free 50.0 GB" in text
    assert len(text.encode("utf-8")) <= d_max()


def d_max() -> int:
    return dg().MAX_BYTES


def test_kill_switch_and_attention_are_reported(populated: dict[str, Any]) -> None:
    root = populated["root"]
    (root / "KILL_SWITCH").write_text("2026-12-05T11:00:00+00:00 phone-kill: test\n", encoding="utf-8")
    text = body(root)
    assert "kill switch: ARMED · 2026-12-05T11:00:00+00:00 phone-kill: test" in text
    assert "\nATTENTION\n" in text and "! Kill switch is ARMED" in text


def test_empty_journal_renders_na_without_raising(root: Path) -> None:
    text = body(root)
    assert "n/a (no journal)" in text
    assert "n/a (no recorder status file)" in text
    assert "Brier n/a" in text and "ECE n/a" in text
    assert "nightly 2026-12-04: calibration candidate no · threshold proposal no" in text
    assert len(text.encode("utf-8")) <= d_max()


def test_render_is_bounded_and_trims_detail_first(night: dict[str, Any]) -> None:
    d = dg()
    inputs = d.collect(make_reader(night["root"]), candidates_dir=night["root"] / "candidates")
    inputs.snapshot["attention"] = [{"level": "warn", "msg": "x" * 300}] * 40
    text = d.render(inputs)
    assert len(text.encode("utf-8")) <= d.MAX_BYTES
    assert "\nACCOUNT\n" in text and "\nRECORDER\n" in text          # detail trimmed, sections kept
    assert "+32 more (truncated)" in text


def test_ece_matches_brier_module(root: Path) -> None:
    from src.review.brier import ece

    add_outcomes(root)
    d = dg()
    inputs = d.collect(make_reader(root), candidates_dir=root / "candidates")
    assert inputs.ece_n == 2 and inputs.ece == pytest.approx(ece([0.8, 0.6], [1, 0]))


# ---------------------------------------------------------------- main(): opt-in, once per day, failures
def _env(root: Path, **extra: str) -> dict[str, str]:
    return {**ENV, "TA_DIGEST_TOKEN": TOKEN, "TA_OPS_STATE_DIR": str(root / "ops"), **extra}


def _main(root: Path, argv: list[str], env: dict[str, str], sent: list, ok: bool = True) -> int:
    def sender(url: str, token: str, title: str, text: str, priority: str) -> bool:
        sent.append({"url": url, "token": token, "title": title, "body": text, "priority": priority})
        return ok
    return dg().main(argv, env=env, root=root, clock=lambda: NOW, sender=sender)


def test_main_dry_run_sends_nothing(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sent: list = []
    assert _main(root, ["--dry-run"], {**ENV}, sent) == 0
    assert sent == [] and "TradingAgents daily" in capsys.readouterr().out
    assert not (root / "ops").exists()


def test_main_unconfigured_exit_0(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sent: list = []
    assert _main(root, [], {**ENV}, sent) == 0
    assert sent == [] and "not configured" in capsys.readouterr().out


def test_main_rejects_non_loopback_http(root: Path) -> None:
    sent: list = []
    assert _main(root, [], _env(root, TA_NTFY_URL="http://example.com"), sent) == 2
    assert sent == []


def test_main_sends_once_per_day(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sent: list = []
    assert _main(root, [], _env(root), sent) == 0
    [msg] = sent
    assert msg["url"] == "http://127.0.0.1:8090/ta-ops" and msg["token"] == TOKEN
    assert msg["title"] == "TradingAgents daily 2026-12-05" and msg["body"].startswith("TradingAgents daily")
    assert json.loads((root / "ops" / "digest.json").read_text())["last_sent"] == "2026-12-05"
    assert _main(root, [], _env(root), sent) == 0 and len(sent) == 1
    assert "already sent" in capsys.readouterr().out
    assert TOKEN not in capsys.readouterr().out


def test_send_failure_exits_1_without_marker(root: Path) -> None:
    sent: list = []
    assert _main(root, [], _env(root), sent, ok=False) == 1
    assert not (root / "ops" / "digest.json").exists()


def test_attention_raises_priority(populated: dict[str, Any]) -> None:
    root = populated["root"]
    (root / "KILL_SWITCH").write_text("x\n", encoding="utf-8")
    sent: list = []
    _main(root, [], _env(root), sent)
    assert sent[0]["priority"] == "4"


# ---------------------------------------------------------------- import boundary
def test_ops_import_boundary() -> None:
    dg()
    allowed = ("src.dashboard.reader", "src.review.brier", "src.common", "src.ops.")   # src.ops.ntfy: specs/12 T1
    for path in (ROOT / "src" / "ops").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) and node.level == 0 else [])
            for n in names:
                if n.startswith("src"):
                    assert n.startswith(allowed), f"{path.name}: {n}"
    for path in (ROOT / "src").rglob("*.py"):
        if "ops" in path.relative_to(ROOT / "src").parts[:1]:
            continue
        assert "src.ops" not in path.read_text(encoding="utf-8"), path


# ---------------------------------------------------------------- review fixes (Phase 5)
def test_trading_is_na_when_trade_details_failed(night: dict[str, Any]) -> None:
    d = dg()
    inputs = d.collect(make_reader(night["root"]), candidates_dir=night["root"] / "candidates")
    inputs.snapshot["trades"] = []
    inputs.snapshot["errors"] = ["trade_details: OperationalError: boom"]
    text = d.render(inputs)
    assert "\nTRADING (24 h)\nn/a (trade details unavailable)\n" in text and "no closed trades" not in text


def test_trading_flags_a_partial_trade_list(night: dict[str, Any]) -> None:
    d = dg()
    inputs = d.collect(make_reader(night["root"]), candidates_dir=night["root"] / "candidates")
    inputs.snapshot["pipeline"]["exits"] = 3                     # more exits than rows: the 50-row cap was hit
    assert "(partial: 1 of 3 closed in 24 h)" in d.render(inputs)


def test_send_survives_http_protocol_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    import http.client

    d = dg()

    def bad(req, timeout):
        raise http.client.BadStatusLine("x")                    # an HTTPException that is not an OSError
    monkeypatch.setattr(d._OPENER, "open", bad)
    assert d.send("http://127.0.0.1:8090/ta-ops", TOKEN, "t", "b", "3") is False
