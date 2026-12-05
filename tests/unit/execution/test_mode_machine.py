"""RED: execution-safety defaults and the mode state machine (CLAUDE.md invariants; 02 §5.1 config.py, §5.7 mode.py, §8)."""

from __future__ import annotations

from pathlib import Path

import pytest

from specs.schemas import ExecutionMode, Mode
from tests.conftest import T0, impl


# ----------------------------------------------------------------------------- EXECUTION_MODE=paper default
@pytest.mark.parametrize(
    ("env", "expected"),
    [({}, ExecutionMode.PAPER), ({"EXECUTION_MODE": "paper"}, ExecutionMode.PAPER),
     ({"EXECUTION_MODE": "LIVE"}, ExecutionMode.PAPER), ({"EXECUTION_MODE": " live"}, ExecutionMode.PAPER),
     ({"EXECUTION_MODE": "garbage"}, ExecutionMode.PAPER), ({"EXECUTION_MODE": "live"}, ExecutionMode.LIVE)],
)
def test_execution_mode_defaults_to_paper(env: dict, expected: ExecutionMode) -> None:
    assert impl("src.common.config").resolve_execution_mode(env) is expected


@pytest.mark.parametrize(("value", "expected"), [("true", True), ("True", False), ("1", False), ("yes", False),
                                                  ("", False), (None, False)])
def test_bool_flags_require_exact_lowercase_true(value: str | None, expected: bool) -> None:
    env = {} if value is None else {"LIVE_TRADING_CONFIRMED": value}
    assert impl("src.common.config").parse_bool_flag(env, "LIVE_TRADING_CONFIRMED") is expected


def test_kill_switch_path_is_anchored_to_project_root_not_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = impl("src.common.config")
    root = tmp_path / "proj"
    root.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    s = cfg.load_settings({"KILL_SWITCH_PATH": "KILL_SWITCH"}, root)
    assert s.kill_switch_path == root / "KILL_SWITCH"
    assert cfg.load_settings({}, root).kill_switch_path == root / "KILL_SWITCH"


def test_allow_short_perps_with_spot_profile_refuses_to_start(tmp_path: Path) -> None:
    cfg, errors = impl("src.common.config"), impl("src.common.errors")
    with pytest.raises(errors.ConfigError):
        cfg.load_settings({"ALLOW_SHORT_PERPS": "true"}, tmp_path)          # default profile uk_spot_market
    s = cfg.load_settings({"ALLOW_SHORT_PERPS": "true", "TA_COST_PROFILE": "perps"}, tmp_path)
    assert s.strategy.shorts_allowed is True


def test_settings_never_hold_the_api_key(tmp_path: Path) -> None:
    s = impl("src.common.config").load_settings({"TYPESAFE_API_KEY": "ts_secret_do_not_leak"}, tmp_path)
    assert "ts_secret_do_not_leak" not in repr(s)


# ----------------------------------------------------------------------------- ModeController
async def _mc(tmp_path: Path, mode: ExecutionMode = ExecutionMode.PAPER):
    j = impl("src.common.journal").Journal(tmp_path / "j.sqlite3")
    await j.start()
    return impl("src.execution.mode").ModeController(mode, j, impl("src.common.clock").ReplayClock(T0))


async def _running(tmp_path: Path):
    mc = await _mc(tmp_path)
    mc.transition(Mode.PREFLIGHT, "boot")
    mc.transition(Mode.PAPER_RUNNING, "preflight ok")
    return mc


async def test_boot_to_paper_running_allows_entries(tmp_path: Path) -> None:
    mc = await _mc(tmp_path)
    assert mc.mode is Mode.BOOT and mc.entries_allowed is False
    mc.transition(Mode.PREFLIGHT, "boot")
    mc.transition(Mode.PAPER_RUNNING, "ok")
    assert mc.entries_allowed is True


async def test_paper_process_can_never_reach_live_running(tmp_path: Path) -> None:
    mc = await _mc(tmp_path)
    mc.transition(Mode.PREFLIGHT, "boot")
    with pytest.raises(ValueError):
        mc.transition(Mode.LIVE_RUNNING, "nope")


@pytest.mark.parametrize("mode", [Mode.DEGRADED, Mode.PAUSED_DAILY, Mode.REDUCE_ONLY, Mode.HALTED])
async def test_no_entries_outside_running_modes(tmp_path: Path, mode: Mode) -> None:
    mc = await _running(tmp_path)
    mc.transition(mode, "test")
    assert mc.entries_allowed is False


async def test_reduce_only_can_return_to_running_or_escalate_to_halt(tmp_path: Path) -> None:
    mc = await _running(tmp_path)
    mc.transition(Mode.REDUCE_ONLY, "dd 10%")
    mc.transition(Mode.PAPER_RUNNING, "operator ack, dd < 10%")
    mc.transition(Mode.REDUCE_ONLY, "dd 10%")
    mc.transition(Mode.HALTED, "dd 15%")
    assert mc.mode is Mode.HALTED


@pytest.mark.parametrize("terminal", [Mode.HALTED, Mode.REFUSED])
async def test_halted_and_refused_are_absorbing(tmp_path: Path, terminal: Mode) -> None:
    mc = await _mc(tmp_path)
    mc.transition(Mode.PREFLIGHT, "boot")
    mc.transition(terminal, "test")
    for to in Mode:
        if to is not terminal:
            with pytest.raises(ValueError):
                mc.transition(to, "escape attempt")


def test_allowed_transitions_table_matches_spec() -> None:
    t = impl("src.execution.mode").ALLOWED_TRANSITIONS
    assert t[Mode.HALTED] == frozenset() and t[Mode.REFUSED] == frozenset()
    assert t[Mode.BOOT] == frozenset({Mode.PREFLIGHT})
    assert Mode.HALTED in t[Mode.PAUSED_DAILY] and Mode.HALTED in t[Mode.REDUCE_ONLY]
    assert Mode.PAPER_RUNNING in t[Mode.REDUCE_ONLY] and Mode.PAPER_RUNNING in t[Mode.PAUSED_DAILY]
    assert Mode.LIVE_RUNNING not in t[Mode.BOOT]


async def test_live_guard_refuses_in_this_build(tmp_path: Path) -> None:
    """No live adapter exists (venue not selected) → guard must fail even with every flag set."""
    cfg, mode_mod, ks_mod = impl("src.common.config"), impl("src.execution.mode"), impl("src.risk.kill_switch")
    s = cfg.load_settings({"EXECUTION_MODE": "live", "LIVE_TRADING_CONFIRMED": "true"}, tmp_path)
    ks = ks_mod.KillSwitch(tmp_path / "KILL_SWITCH")
    calibrator = impl("src.risk.calibration").Calibrator(None)
    result = mode_mod.live_guard(s, ks, calibrator, reconciled=True, tls_ok=True)
    assert result.ok is False and result.reasons
