"""src/main.py defaults strictly to EXECUTION_MODE=paper and refuses live (no live adapter in this build)."""

from __future__ import annotations

import json

import pytest

from tests.conftest import impl


@pytest.mark.parametrize("env", [{}, {"EXECUTION_MODE": "LIVE"}, {"EXECUTION_MODE": "garbage"}])
def test_print_config_reports_paper_by_default(env: dict, capsys: pytest.CaptureFixture[str]) -> None:
    assert impl("src.main").main(["--print-config"], env=env) == 0
    cfg = json.loads(capsys.readouterr().out)
    assert cfg["execution_mode"] == "paper"


def test_print_config_never_contains_secrets(capsys: pytest.CaptureFixture[str]) -> None:
    impl("src.main").main(["--print-config"], env={"TYPESAFE_API_KEY": "ts_secret_do_not_leak"})
    assert "ts_secret_do_not_leak" not in capsys.readouterr().out


def test_live_request_is_refused_without_touching_the_network(monkeypatch: pytest.MonkeyPatch) -> None:
    trader_main = impl("src.trader.main")

    def boom(*a, **k):  # any network/client construction would be a bug on this path
        raise AssertionError("live path must refuse before building clients")

    monkeypatch.setattr(trader_main, "_jev_client", boom)
    monkeypatch.setattr(trader_main, "install_system_trust", boom)
    code = impl("src.main").main([], env={"EXECUTION_MODE": "live", "LIVE_TRADING_CONFIRMED": "true"})
    assert code == 3


def test_reset_state_requires_confirm_and_archives(tmp_path, capsys) -> None:
    import asyncio
    from datetime import datetime, timezone

    from src.common.journal import Journal
    from src.main import main

    env = {"TA_DATA_DIR": str(tmp_path)}
    j = Journal(tmp_path / "journal.sqlite3")
    asyncio.run(j.start())
    j.save_state(datetime(2026, 12, 5, tzinfo=timezone.utc), {"version": 1})
    j.close_sync()
    assert main(["--reset-state"], env=env) == 2                 # no --confirm → refused, nothing changed
    assert main(["--reset-state", "--confirm"], env=env) == 0
    j.start_sync()
    try:
        assert j.load_state() is None and j.rows("SELECT COUNT(*) FROM trader_state_archive")[0][0] == 1
    finally:
        j.close_sync()
