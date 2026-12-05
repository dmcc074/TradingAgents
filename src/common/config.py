"""Process settings (02 §5.1). Execution-safety defaults live here.

- EXECUTION_MODE missing / unknown / not exactly "live" → PAPER.
- Boolean flags are True only for the exact lowercase string "true".
- KILL_SWITCH_PATH and TA_DATA_DIR are resolved against the project root, never the CWD.
- Secrets are never stored on Settings.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from pydantic import ValidationError

from specs.schemas import ExecutionMode, StrategyConfig
from src.common.errors import ConfigError

_COST_PROFILES = ("uk_spot_limit", "uk_spot_market", "perps")


def project_root() -> Path:
    """Directory containing pyproject.toml (this file lives at <root>/src/common/config.py)."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    raise ConfigError("project root (pyproject.toml) not found")


def resolve_execution_mode(env: Mapping[str, str]) -> ExecutionMode:
    return ExecutionMode.LIVE if env.get("EXECUTION_MODE") == "live" else ExecutionMode.PAPER


def parse_bool_flag(env: Mapping[str, str], name: str) -> bool:
    return env.get(name) == "true"


def _anchored(value: str | None, root: Path, default: str) -> Path:
    p = Path(value) if value else Path(default)
    return p if p.is_absolute() else (root / p)


@dataclass(frozen=True)
class Settings:
    execution_mode: ExecutionMode
    live_trading_confirmed: bool
    allow_short_perps: bool
    kill_switch_path: Path
    data_dir: Path
    strategy: StrategyConfig
    root: Path


def load_toml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    with path.open("rb") as fh:
        return tomllib.load(fh)


def load_settings(env: Mapping[str, str], root: Path) -> Settings:
    root = Path(root).resolve()
    allow_short = parse_bool_flag(env, "ALLOW_SHORT_PERPS")
    profile = env.get("TA_COST_PROFILE", "uk_spot_market")
    if profile not in _COST_PROFILES:
        raise ConfigError(f"TA_COST_PROFILE must be one of {_COST_PROFILES}")
    strategy_file = load_toml(root / "config" / "strategy.toml").get("strategy", {})
    strategy_fields = {**strategy_file, "cost_profile": profile, "allow_short_perps": allow_short}
    try:
        strategy = StrategyConfig(**strategy_fields)
    except ValidationError as exc:
        raise ConfigError(f"invalid strategy configuration: {exc.errors()[0]['msg']}") from exc
    return Settings(
        execution_mode=resolve_execution_mode(env),
        live_trading_confirmed=parse_bool_flag(env, "LIVE_TRADING_CONFIRMED"),
        allow_short_perps=allow_short,
        kill_switch_path=_anchored(env.get("KILL_SWITCH_PATH"), root, "KILL_SWITCH"),
        data_dir=_anchored(env.get("TA_DATA_DIR"), root, "data"),
        strategy=strategy,
        root=root,
    )


def read_dotenv(path: Path) -> dict[str, str]:
    """Minimal KEY=VALUE reader. Values are returned, never logged."""
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out
