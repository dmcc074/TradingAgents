"""Architecture boundaries enforced by test (02 ADR-0003 / L9, ADR-0004, CLAUDE.md).

- The recorder is decoupled: it never imports trading, model, risk, execution or state code, nor typesafe_sdk / numpy.
- Nothing under src/ imports AgenKit (a dev kit) or the research/ tree.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import impl

ROOT = Path(__file__).resolve().parents[2]
RECORDER_FORBIDDEN = ("src.trader", "src.reflex", "src.risk", "src.execution", "src.state", "src.backtest",
                      "src.review", "typesafe_sdk", "numpy")


def _imports(path: Path) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            out.add(node.module)
    return out


def _hits(mods: set[str], banned: tuple[str, ...]) -> set[str]:
    return {m for m in mods for b in banned if m == b or m.startswith(b + ".")}


def test_recorder_static_imports_stay_inside_the_allowed_surface() -> None:
    impl("src.recorder.service")
    for pkg in ("recorder", "marketdata"):
        for path in (ROOT / "src" / pkg).rglob("*.py"):
            assert not _hits(_imports(path), RECORDER_FORBIDDEN), path.relative_to(ROOT).as_posix()


def test_recorder_runtime_import_closure_excludes_trading_stack() -> None:
    impl("src.recorder.service")
    code = (
        "import sys, json; sys.path.insert(0, sys.argv[1]);"
        "import src.recorder.__main__, src.recorder.service, src.marketdata.hyperliquid_public;"
        "print(json.dumps(sorted(sys.modules)))"
    )
    proc = subprocess.run([sys.executable, "-I", "-c", code, str(ROOT)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-2000:]
    loaded = set(json.loads(proc.stdout))
    assert not _hits(loaded, RECORDER_FORBIDDEN)


@pytest.mark.parametrize("banned", [("agenkit",), ("research",)])
def test_runtime_code_never_imports_dev_kit_or_research(banned: tuple[str, ...]) -> None:
    src = ROOT / "src"
    if not src.exists():
        pytest.fail("RED — not implemented yet: src/ (Phase 4)", pytrace=False)
    for path in src.rglob("*.py"):
        assert not _hits(_imports(path), banned), path.relative_to(ROOT).as_posix()


def test_specs_schemas_has_no_runtime_dependencies_beyond_pydantic() -> None:
    allowed = {"__future__", "hashlib", "math", "re", "datetime", "enum", "typing", "uuid", "pydantic", "decimal",
               "collections", "collections.abc", "dataclasses", "functools"}
    mods = _imports(ROOT / "specs" / "schemas.py")
    assert {m.split(".")[0] for m in mods} <= {a.split(".")[0] for a in allowed}, mods


W0_OFFLINE = ("src.backtest.structure_grid", "src.backtest.structure_cli", "src.backtest.kline_bars")


@pytest.mark.parametrize("pkg", ["trader", "risk", "execution", "reflex", "state", "recorder", "marketdata"])
def test_runtime_packages_never_import_w0_offline_research(pkg: str) -> None:
    impl("src.backtest.structure_grid")
    for path in (ROOT / "src" / pkg).rglob("*.py"):
        assert not _hits(_imports(path), W0_OFFLINE), path.relative_to(ROOT).as_posix()


# W8 T5 (specs/15): every boundary test above reads only absolute imports (level == 0). A relative import
# (`from ..execution import x`) would slip past all of them, so src/ uses absolute imports only.
def test_src_uses_absolute_imports_only() -> None:
    for path in (ROOT / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            assert not (isinstance(node, ast.ImportFrom) and node.level > 0), (
                f"{path.relative_to(ROOT).as_posix()}:{node.lineno} relative import")


OPS_FORBIDDEN = ("src.trader", "src.reflex", "src.risk", "src.execution", "src.state", "src.backtest",
                 "src.recorder", "src.marketdata", "typesafe_sdk", "numpy")


@pytest.mark.parametrize("module", ["src.ops.tradebot", "src.ops.digest", "src.ops.ntfy"])
def test_ops_runtime_import_closure_excludes_trading_stack(module: str) -> None:
    """T1: the notifier can read the journal but can never reach order, risk or model code, even transitively."""
    impl(module)
    code = f"import sys, json; sys.path.insert(0, sys.argv[1]); import {module}; print(json.dumps(sorted(sys.modules)))"
    proc = subprocess.run([sys.executable, "-I", "-c", code, str(ROOT)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert not _hits(set(json.loads(proc.stdout)), OPS_FORBIDDEN)
