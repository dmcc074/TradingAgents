"""Trip-only phone kill listener (deploy/ubuntu/ta_killbot.py; specs/09 W5, specs/10 T2-T3).

The listener may only ever CREATE the kill-switch file. These tests pin the command rules, the staleness guard,
the idempotent trip (same file format as src.risk.kill_switch), the state file, and, statically, that the module
is stdlib-only and contains no way to delete, rename or overwrite anything but its own state file.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy" / "ubuntu"
SCRIPT = DEPLOY / "ta_killbot.py"
UTC = timezone.utc
NOW = datetime(2026, 12, 7, 9, 30, tzinfo=UTC)
TOKEN = "tk_secrettokenvalue0000000000000"


def load() -> ModuleType:
    if not SCRIPT.is_file():
        pytest.fail("RED — not implemented yet: deploy/ubuntu/ta_killbot.py (Phase 4)", pytrace=False)
    spec = importlib.util.spec_from_file_location("ta_killbot", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ta_killbot"] = mod                     # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(mod)
    return mod


def env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {"TA_KILLBOT_TOKEN": TOKEN, "TA_KILL_SWITCH_PATH": str(tmp_path / "KILL_SWITCH"),
            "TA_OPS_STATE_DIR": str(tmp_path / "ops"), **extra}


def msg(kb: ModuleType, text: str, *, age_s: float = 5, event: str = "message", topic: str = "ta-cmd",
        mid: str = "m1"):
    return kb.Msg(id=mid, time=int(NOW.timestamp() - age_s), event=event, topic=topic, text=text)


# ---------------------------------------------------------------- configuration
def test_config_unconfigured_and_url_rules(tmp_path: Path) -> None:
    kb = load()
    assert kb.Config.from_env({}) is None                                   # opt-in: no token → do nothing
    assert kb.Config.from_env({"TA_KILLBOT_TOKEN": "  "}) is None
    cfg = kb.Config.from_env(env(tmp_path))
    assert cfg.url == "http://127.0.0.1:8090" and cfg.max_age_s == 600
    assert cfg.kill_path == tmp_path / "KILL_SWITCH" and cfg.state_path == tmp_path / "ops" / "killbot.json"
    assert (cfg.cmd_topic, cfg.ops_topic) == ("ta-cmd", "ta-ops")
    for ok in ("http://localhost:8090", "http://127.0.0.1:9000", "https://box.tail1234.ts.net"):
        assert kb.Config.from_env(env(tmp_path, TA_NTFY_URL=ok)).url == ok
    for bad in ("http://example.com", "http://127.0.0.1.evil.example", "http://10.0.0.5:8090", "ftp://127.0.0.1",
                "127.0.0.1:8090"):
        with pytest.raises(kb.ConfigError):
            kb.Config.from_env(env(tmp_path, TA_NTFY_URL=bad))
    with pytest.raises(kb.ConfigError):
        kb.Config.from_env(env(tmp_path, TA_KILL_SWITCH_PATH="KILL_SWITCH"))          # must be absolute
    with pytest.raises(kb.ConfigError):
        kb.Config.from_env(env(tmp_path, TA_KILL_MAX_AGE_S="ten"))


def test_config_repr_hides_the_token(tmp_path: Path) -> None:
    kb = load()
    cfg = kb.Config.from_env(env(tmp_path))
    assert TOKEN not in repr(cfg) and TOKEN not in str(cfg)


# ---------------------------------------------------------------- parsing + decisions
def test_parse_line() -> None:
    kb = load()
    line = json.dumps({"id": "abc", "time": 1765100000, "event": "message", "topic": "ta-cmd", "message": "/kill"})
    assert kb.parse_line(line.encode()) == kb.Msg("abc", 1765100000, "message", "ta-cmd", "/kill")
    assert kb.parse_line(b'{"id":"k","time":1,"event":"keepalive","topic":"ta-cmd"}').text == ""
    for bad in (b"", b"not json", b"[1,2]", b'{"id":"x"}', b'{"id":"x","time":"soon","event":"message"}'):
        assert kb.parse_line(bad) is None


def test_decide_commands(tmp_path: Path) -> None:
    kb = load()
    cfg = kb.Config.from_env(env(tmp_path))
    now = NOW.timestamp()
    assert kb.decide(msg(kb, "/kill"), now, cfg) == kb.Trip("no reason given")
    assert kb.decide(msg(kb, "  /KILL  flash crash on ETH "), now, cfg) == kb.Trip("flash crash on ETH")
    long = kb.decide(msg(kb, "/kill " + "x" * 300 + "\nsecond line"), now, cfg)
    assert isinstance(long, kb.Trip) and len(long.reason) == 120 and "\n" not in long.reason
    assert kb.decide(msg(kb, "/status"), now, cfg) == kb.Status()
    assert kb.decide(msg(kb, "/Status please"), now, cfg) == kb.Status()
    for other in ("/clear", "/resume", "/unkill", "rm -f /var/lib/tradingagents/KILL_SWITCH", "", "kill",
                  "/killall", "please /kill"):
        assert kb.decide(msg(kb, other), now, cfg) == kb.Unknown(), other


def test_decide_ignores_non_messages_wrong_topic_stale_and_future(tmp_path: Path) -> None:
    kb = load()
    cfg = kb.Config.from_env(env(tmp_path))
    now = NOW.timestamp()
    for m in (msg(kb, "/kill", event="open"), msg(kb, "/kill", event="keepalive"),
              msg(kb, "/kill", event="poll_request"), msg(kb, "/kill", topic="ta-ops"),
              msg(kb, "/kill", age_s=601), msg(kb, "/kill", age_s=-61)):
        assert isinstance(kb.decide(m, now, cfg), kb.Ignore), m
    assert kb.decide(msg(kb, "/kill", age_s=600), now, cfg) == kb.Trip("no reason given")     # boundary: kept
    assert kb.decide(msg(kb, "/kill", age_s=-60), now, cfg) == kb.Trip("no reason given")     # small skew: kept


# ---------------------------------------------------------------- trip
def test_trip_creates_once_and_keeps_first_reason(tmp_path: Path) -> None:
    kb = load()
    path = tmp_path / "KILL_SWITCH"
    created, first = kb.trip(path, "first", NOW)
    assert created and first == f"{NOW.isoformat()} phone-kill: first"
    assert path.read_text(encoding="utf-8") == first + "\n"
    created, again = kb.trip(path, "second", NOW)
    assert not created and again == first
    assert path.read_text(encoding="utf-8") == first + "\n"
    path.unlink()                                               # an operator-created empty file is respected too
    path.write_text("", encoding="utf-8")
    assert kb.trip(path, "x", NOW) == (False, "")
    assert path.read_text(encoding="utf-8") == ""


def test_trip_format_matches_killswitch(tmp_path: Path) -> None:
    from src.risk.kill_switch import KillSwitch

    kb = load()
    KillSwitch(tmp_path / "a").trip("phone-kill: same")
    kb.trip(tmp_path / "b", "same", NOW)
    shape = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?\+00:00 phone-kill: same\n$")
    for name in ("a", "b"):
        assert shape.match((tmp_path / name).read_text(encoding="utf-8")), name


# ---------------------------------------------------------------- state
def test_state_roundtrip_and_corrupt_file(tmp_path: Path) -> None:
    kb = load()
    p = tmp_path / "ops" / "killbot.json"
    assert kb.State.load(p) == kb.State(None, None)                         # missing → empty, dir not required
    kb.State("abc", 1765100000).save(p)
    assert kb.State.load(p) == kb.State("abc", 1765100000)
    assert not list(p.parent.glob("*.tmp"))
    p.write_text("{truncated", encoding="utf-8")
    assert kb.State.load(p) == kb.State(None, None)
    p.write_text(json.dumps({"last_id": 5, "last_time": "x"}), encoding="utf-8")
    assert kb.State.load(p) == kb.State(None, None)


# ---------------------------------------------------------------- static guarantees
def _tree() -> ast.Module:
    load()
    return ast.parse(SCRIPT.read_text(encoding="utf-8"))


def _enclosing_functions(tree: ast.AST) -> dict[ast.AST, str]:
    owner: dict[ast.AST, str] = {}

    def walk(node: ast.AST, fn: str) -> None:
        for child in ast.iter_child_nodes(node):
            name = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn
            owner[child] = name
            walk(child, name)
    walk(tree, "<module>")
    return owner


def test_killbot_is_stdlib_only() -> None:
    mods: set[str] = set()
    for node in ast.walk(_tree()):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            mods.add(node.module.split(".")[0])
    assert mods and mods <= set(sys.stdlib_module_names) | {"__future__"}, mods - set(sys.stdlib_module_names)


def test_killbot_never_deletes_renames_or_overwrites() -> None:
    tree = _tree()
    owner = _enclosing_functions(tree)
    banned = {"unlink", "remove", "rmdir", "rename", "rmtree", "removedirs", "truncate", "ftruncate", "chmod",
              "chown", "write_text", "write_bytes", "symlink_to", "link"}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
        assert name not in banned, f"line {node.lineno}: {name}"
        if name == "replace" and isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "os":
            assert owner[node] == "save", f"line {node.lineno}: os.replace outside State.save"
        if name == "open" and isinstance(f, ast.Name):                       # builtin open(): only the state temp
            mode = node.args[1].value if len(node.args) > 1 and isinstance(node.args[1], ast.Constant) else "r"
            if any(c in str(mode) for c in "wax+"):
                assert owner[node] == "save", f"line {node.lineno}: write-mode open outside State.save"
        if name == "open" and isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "os":
            assert owner[node] == "trip", f"line {node.lineno}: os.open outside trip"
            flags = ast.unparse(node.args[1])
            assert "O_EXCL" in flags and "O_CREAT" in flags and "O_TRUNC" not in flags, flags
