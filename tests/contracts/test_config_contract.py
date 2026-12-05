"""Contract: locked configuration invariants (02 §0 L1–L8) and JSON-Schema freshness. GREEN at Gate 3."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from specs.schemas import (
    CostScenario,
    MapperThresholds,
    ReflexConfig,
    ReflexDecision,
    RiskLimits,
    SnapshotEnvelope,
    StrategyConfig,
)

pytestmark = pytest.mark.contract
SPECS = Path(__file__).resolve().parents[2] / "specs"


# ----------------------------------------------------------------------------- L8 risk ladder
def test_risk_ladder_defaults_are_the_locked_values() -> None:
    lim = RiskLimits()
    assert (lim.daily_loss_limit, lim.dd_step_down, lim.dd_reduce_only, lim.dd_halt) == (0.03, 0.05, 0.10, 0.15)
    assert (lim.kelly_multiplier, lim.step_down_kelly_multiplier, lim.step_down_cap_factor) == (0.25, 0.125, 0.5)


@pytest.mark.parametrize(
    "override",
    [
        {"daily_loss_limit": 0.04},           # > 3 %
        {"daily_loss_limit": 0.02},           # locked, not merely capped
        {"dd_step_down": 0.06},
        {"dd_reduce_only": 0.12},
        {"dd_halt": 0.20},
        {"kelly_multiplier": 0.30},           # > quarter Kelly
        {"step_down_kelly_multiplier": 0.20}, # step-down must be eighth Kelly or less
        {"step_down_cap_factor": 0.75},
        {"step_down_clear_below": 0.06},      # hysteresis must sit below 5 %
        {"confidence_gate": 0.70},
        {"min_setup_quality": 1},
    ],
)
def test_risk_ladder_cannot_be_loosened(override: dict) -> None:
    with pytest.raises(ValidationError):
        RiskLimits(**override)


# ----------------------------------------------------------------------------- L1 / L3 strategy
def test_cadence_is_locked_to_five_minutes() -> None:
    assert StrategyConfig().decision_interval_s == 300
    with pytest.raises(ValidationError):
        StrategyConfig(decision_interval_s=60)


def test_default_target_is_uk_spot_long_flat() -> None:
    s = StrategyConfig()
    assert s.cost_profile == "uk_spot_market" and s.allow_short_perps is False and s.shorts_allowed is False


@pytest.mark.parametrize("profile", ["uk_spot_limit", "uk_spot_market"])
def test_allow_short_perps_with_spot_profile_is_a_config_error(profile: str) -> None:
    with pytest.raises(ValidationError, match="perps"):
        StrategyConfig(cost_profile=profile, allow_short_perps=True)


def test_shorts_require_flag_and_perp_profile() -> None:
    assert StrategyConfig(cost_profile="perps", allow_short_perps=True).shorts_allowed is True
    assert StrategyConfig(cost_profile="perps", allow_short_perps=False).shorts_allowed is False


# ----------------------------------------------------------------------------- L4 / L6 reflex
def test_reflex_ensemble_and_budget_are_locked() -> None:
    cfg = ReflexConfig()
    assert (cfg.k, cfg.min_ok, cfg.max_state_tokens, cfg.model_id) == (5, 3, 360, "jev-1.14.0")
    for bad in ({"k": 3}, {"max_state_tokens": 400}, {"model_id": "jev-latest"}, {"min_ok": 2}, {"budget_s": 3.0}):
        with pytest.raises(ValidationError):
            ReflexConfig(**bad)


def test_consensus_threshold_cannot_drop_below_four_of_five() -> None:
    assert MapperThresholds().min_direction_consensus == 0.8
    with pytest.raises(ValidationError):
        MapperThresholds(min_direction_consensus=0.6)


# ----------------------------------------------------------------------------- L2 cost profiles
def test_cost_profiles_kind_consistency() -> None:
    CostScenario(name="perps", venue_kind="perp", maker_bp=2, taker_bp=5, entry_liquidity="taker",
                 source_url="https://www.kraken.com/pro/fees", retrieved="2026-12-05")
    with pytest.raises(ValidationError):
        CostScenario(name="uk_spot_market", venue_kind="perp", maker_bp=40, taker_bp=80, entry_liquidity="taker",
                     source_url="https://www.kraken.com/pro/fees", retrieved="2026-12-05")


# ----------------------------------------------------------------------------- exported JSON Schemas are current
@pytest.mark.parametrize(
    ("filename", "model"),
    [("reflex_decision.schema.json", ReflexDecision), ("snapshot.schema.json", SnapshotEnvelope)],
)
def test_exported_json_schema_is_up_to_date(filename: str, model: type) -> None:
    on_disk = json.loads((SPECS / filename).read_text(encoding="utf-8"))
    assert on_disk == model.model_json_schema(mode="serialization"), "run: uv run python -m specs.export_json_schema"
