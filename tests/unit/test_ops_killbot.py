"""Trip-only phone kill listener (deploy/ubuntu/ta_killbot.py; specs/09 W5, specs/16 T2-T3).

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


# ================================================================ T3: the network loop against a fake ntfy server
import os  # noqa: E402
import subprocess  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402
from urllib.parse import parse_qs, urlsplit  # noqa: E402


class FakeNtfy:
    """Scripted ntfy: each GET /ta-cmd/json pops the next script item; POST /ta-ops is recorded.

    A script item is either a list of NDJSON objects (streamed, then the connection closes) or an int status
    code (with optional headers as a (code, headers) tuple). When the script runs out, every GET gets 401, which
    ends `run()` with exit 2, so a test never hangs.
    """

    def __init__(self, script: list) -> None:
        self.script = list(script)
        self.gets: list[dict] = []
        self.posts: list[dict] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a: object) -> None:
                pass

            def do_GET(self) -> None:                                   # noqa: N802
                parts = urlsplit(self.path)
                fake.gets.append({"path": parts.path, "since": parse_qs(parts.query).get("since", [None])[0],
                                  "auth": self.headers.get("Authorization")})
                item = fake.script.pop(0) if fake.script else 401
                if isinstance(item, (int, tuple)):
                    code, headers = item if isinstance(item, tuple) else (item, {})
                    self.send_response(code)
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()
                for obj in item:
                    line = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
                    self.wfile.write(line + b"\n")
                    self.wfile.flush()

            def do_POST(self) -> None:                                  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
                fake.posts.append({"path": self.path, "title": self.headers.get("Title"),
                                   "priority": self.headers.get("Priority"), "tags": self.headers.get("Tags"),
                                   "auth": self.headers.get("Authorization"), "body": body})
                self.send_response(200)
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def ntfy():
    made: list[FakeNtfy] = []

    def make(script: list) -> FakeNtfy:
        made.append(FakeNtfy(script))
        return made[-1]
    yield make
    for f in made:
        f.close()


def cmd(text: str, mid: str, *, age_s: float = 2, event: str = "message") -> dict:
    return {"id": mid, "time": int(time.time() - age_s), "event": event, "topic": "ta-cmd", "message": text}


def run(kb: ModuleType, tmp_path: Path, fake: FakeNtfy, **kw):
    sleeps: list[float] = []
    cfg = kb.Config.from_env(env(tmp_path, TA_NTFY_URL=fake.url))
    code = kb.run(cfg, sleep=kw.pop("sleep", sleeps.append), **kw)
    return code, sleeps


def test_kill_end_to_end_blocks_g0(tmp_path: Path, ntfy) -> None:
    from specs.schemas import Mode, ReasonCode
    from tests.conftest import make_decision, make_envelope
    from tests.unit.risk.test_risk_engine import _book, _engine, _flat_portfolio

    kb = load()
    fake = ntfy([[{"id": "o", "time": int(time.time()), "event": "open", "topic": "ta-cmd"},
                  cmd("/kill eth flash crash", "m1")]])
    code, _ = run(kb, tmp_path, fake)
    assert code == 2                                                     # script exhausted → 401 → exit 2
    assert fake.gets[0]["auth"] == f"Bearer {TOKEN}" and fake.gets[0]["path"] == "/ta-cmd/json"
    text = (tmp_path / "KILL_SWITCH").read_text(encoding="utf-8")
    assert text.endswith(" phone-kill: eth flash crash\n")
    [post] = fake.posts
    assert post["path"] == "/ta-ops" and post["priority"] == "5" and "KILL SWITCH TRIPPED" in post["title"]
    assert post["auth"] == f"Bearer {TOKEN}" and text.strip() in post["body"]
    # the trader's own gate now refuses everything: the same file, through the real RiskEngine
    (tmp_path / "KILL_SWITCH").replace(tmp_path / "KS")
    out = _engine(tmp_path).authorize(make_decision(), make_envelope(), _flat_portfolio(), _book(),
                                      Mode.PAPER_RUNNING)
    assert out.reason is ReasonCode.G0_KILL_SWITCH


def test_second_kill_reports_already_tripped(tmp_path: Path, ntfy) -> None:
    kb = load()
    fake = ntfy([[cmd("/kill first", "m1"), cmd("/kill second", "m2")]])
    run(kb, tmp_path, fake)
    first = (tmp_path / "KILL_SWITCH").read_text(encoding="utf-8").strip()
    assert first.endswith("phone-kill: first")
    assert [p["priority"] for p in fake.posts] == ["5", "4"]
    assert "already tripped" in fake.posts[1]["title"].lower() and first in fake.posts[1]["body"]


def test_unknown_and_stale_commands(tmp_path: Path, ntfy, capsys: pytest.CaptureFixture[str]) -> None:
    kb = load()
    fake = ntfy([[cmd("/clear", "m1"), cmd("/kill old", "m2", age_s=900), b"{not json"]])
    run(kb, tmp_path, fake)
    assert not (tmp_path / "KILL_SWITCH").exists()
    [post] = fake.posts                                                  # stale: logged, never answered
    assert "unknown command" in post["body"] and "/kill" in post["body"] and "/status" in post["body"]
    out = capsys.readouterr().out
    assert "stale command" in out and "malformed line" in out


def test_status_reads_only_the_kill_file(tmp_path: Path, ntfy, monkeypatch: pytest.MonkeyPatch) -> None:
    kb = load()
    opened: list[Path] = []
    real_open = open
    monkeypatch.setattr(kb, "open", lambda p, *a, **k: opened.append(Path(p)) or real_open(p, *a, **k),
                        raising=False)
    fake = ntfy([[cmd("/status", "m1")], [cmd("/kill x", "m2"), cmd("/status", "m3")]])
    run(kb, tmp_path, fake)
    clear, _, tripped = fake.posts
    assert "clear" in clear["body"].lower() and "up " in clear["body"] and clear["priority"] == "3"
    assert "TRIPPED" in tripped["body"] and "phone-kill: x" in tripped["body"]
    state = tmp_path / "ops" / "killbot.json"
    assert set(opened) <= {tmp_path / "KILL_SWITCH", state, state.with_name("killbot.json.tmp")}, opened


def test_since_resumes_from_persisted_id_after_restart(tmp_path: Path, ntfy) -> None:
    kb = load()
    before = int(time.time())
    first = ntfy([[cmd("/status", "m1")]])
    run(kb, tmp_path, first)
    assert before - 600 - 2 <= int(first.gets[0]["since"]) <= int(time.time()) - 600     # fresh: the age window
    assert json.loads((tmp_path / "ops" / "killbot.json").read_text())["last_id"] == "m1"
    second = ntfy([[cmd("/status", "m1"), cmd("/status", "m2")]])           # server replays m1: not re-handled
    run(kb, tmp_path, second)
    assert second.gets[0]["since"] == "m1"
    assert len(second.posts) == 1


def test_old_persisted_id_falls_back_to_the_age_window(tmp_path: Path, ntfy) -> None:
    kb = load()
    kb.State("ancient", int(time.time()) - 86_400).save(tmp_path / "ops" / "killbot.json")
    fake = ntfy([])
    run(kb, tmp_path, fake)
    assert fake.gets[0]["since"].isdigit()


def test_reconnect_after_stream_drop_uses_last_id(tmp_path: Path, ntfy) -> None:
    kb = load()
    fake = ntfy([[cmd("/status", "m1")], 503, [cmd("/status", "m2")]])
    code, sleeps = run(kb, tmp_path, fake)
    assert code == 2
    assert [g["since"] for g in fake.gets[1:]] == ["m1", "m1", "m2"]
    assert len(fake.posts) == 2 and sleeps == [1, 2, 1]                  # clean close 1 s, 503 → backoff 2 s


def test_401_exits_2_and_403_too(tmp_path: Path, ntfy) -> None:
    kb = load()
    assert run(kb, tmp_path, ntfy([401]))[0] == 2
    assert run(kb, tmp_path, ntfy([403]))[0] == 2


def test_429_honours_retry_after(tmp_path: Path, ntfy) -> None:
    kb = load()
    code, sleeps = run(kb, tmp_path, ntfy([(429, {"Retry-After": "7"}), (429, {"Retry-After": "99999"}),
                                           (429, {})]))
    assert code == 2 and sleeps == [7, 300, 30]


def _refused(req, timeout):                       # an unreachable ntfy, without Windows' ~2 s connect retries
    raise ConnectionRefusedError(111, "Connection refused")


def test_unreachable_exits_3_with_capped_backoff(tmp_path: Path) -> None:
    kb = load()
    t = [time.time()]
    sleeps: list[float] = []

    def sleep(s: float) -> None:
        sleeps.append(s)
        t[0] += s
    cfg = kb.Config.from_env(env(tmp_path))
    assert kb.run(cfg, opener=_refused, clock=lambda: t[0], sleep=sleep) == 3
    assert sleeps[:6] == [2, 4, 8, 16, 32, 60] and max(sleeps) == 60 and sum(sleeps) <= 600 + 60


def test_publish_failure_keeps_the_trip(tmp_path: Path, ntfy, monkeypatch: pytest.MonkeyPatch) -> None:
    kb = load()
    fake = ntfy([[cmd("/kill boom", "m1")]])
    monkeypatch.setattr(kb, "publish", lambda *a, **k: False)
    run(kb, tmp_path, fake)
    assert (tmp_path / "KILL_SWITCH").exists()


def test_trip_failure_alerts_and_exits_4(tmp_path: Path, ntfy) -> None:
    kb = load()
    fake = ntfy([[cmd("/kill x", "m1")]])
    cfg = kb.Config.from_env(env(tmp_path, TA_NTFY_URL=fake.url,
                                 TA_KILL_SWITCH_PATH=str(tmp_path / "missing-dir" / "KILL_SWITCH")))
    assert kb.run(cfg, sleep=lambda s: None) == 4
    [post] = fake.posts
    assert post["priority"] == "5" and "FAILED" in post["title"]
    assert not (tmp_path / "ops" / "killbot.json").exists()             # not marked done: retried after restart


def test_token_never_logged(tmp_path: Path, ntfy, capsys: pytest.CaptureFixture[str]) -> None:
    kb = load()
    run(kb, tmp_path, ntfy([[b"garbage", cmd("/nope", "m1")], 500, (429, {"Retry-After": "1"}), 401]))
    t = [time.time()]
    cfg = kb.Config.from_env(env(tmp_path))
    assert kb.run(cfg, opener=_refused, clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s)) == 3
    assert kb.main([], env={"TA_KILLBOT_TOKEN": TOKEN, "TA_NTFY_URL": "http://evil.example"}) == 2
    out = capsys.readouterr()
    assert TOKEN not in out.out and TOKEN not in out.err
    assert "127.0.0.1:" not in out.out                                   # no URLs either


def test_main_unconfigured_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    kb = load()
    assert kb.main([], env={}) == 0
    assert "not configured" in capsys.readouterr().out


def test_runs_under_isolated_system_python() -> None:
    load()
    clean = {k: v for k, v in os.environ.items() if not k.startswith("TA_")}
    out = subprocess.run([sys.executable, "-I", str(SCRIPT)], env=clean, capture_output=True, text=True,
                         timeout=30, check=False)
    assert out.returncode == 0, out.stderr
    assert "not configured" in out.stdout


# ================================================================ review fixes (Phase 5)
import http.client  # noqa: E402
import urllib.error  # noqa: E402


class _Resp:
    def __init__(self, lines: list) -> None:
        self.lines = list(lines)

    def __enter__(self):
        return self

    def __exit__(self, *a: object) -> None:
        pass

    def readline(self, n: int = -1) -> bytes:
        item = self.lines.pop(0) if self.lines else b""
        if isinstance(item, BaseException):
            raise item
        return item


def _http_error(code: int, headers: dict | None = None) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://127.0.0.1:8090/ta-cmd/json", code, "x", headers or {}, None)


def _scripted(*items):
    calls = list(items)

    def opener(req, timeout):
        item = calls.pop(0) if calls else _http_error(401)
        if isinstance(item, BaseException):
            raise item
        return item
    return opener


def test_broken_chunked_stream_backs_off_instead_of_crashing(tmp_path: Path) -> None:
    kb = load()
    cfg = kb.Config.from_env(env(tmp_path))
    sleeps: list[float] = []
    opener = _scripted(_Resp([http.client.IncompleteRead(b"")]), http.client.RemoteDisconnected("gone"))
    assert kb.run(cfg, opener=opener, sleep=sleeps.append) == 2
    assert sleeps == [2, 4]


def test_publish_survives_http_protocol_errors(tmp_path: Path) -> None:
    kb = load()
    cfg = kb.Config.from_env(env(tmp_path))
    assert kb.publish(cfg, _scripted(http.client.BadStatusLine("x")), "t", "b", "3", "x") is False


def test_state_save_failure_keeps_streaming_without_repeats(tmp_path: Path, ntfy, monkeypatch: pytest.MonkeyPatch,
                                                            capsys: pytest.CaptureFixture[str]) -> None:
    kb = load()

    def boom(self, path):
        raise PermissionError(13, "denied")
    monkeypatch.setattr(kb.State, "save", boom)
    fake = ntfy([[cmd("/status", "m1"), cmd("/status", "m2")], [cmd("/status", "m1"), cmd("/status", "m2")]])
    run(kb, tmp_path, fake)
    assert len(fake.posts) == 2                                          # replayed m1/m2 are not answered again
    out = capsys.readouterr().out
    assert "state file not saved (PermissionError)" in out and "unreachable" not in out


def test_trip_reports_tripped_when_only_the_reason_write_fails(tmp_path: Path, ntfy,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    kb = load()

    def full(fd, data):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(kb, "_write_all", full)
    created, first = kb.trip(tmp_path / "KILL_SWITCH", "x", NOW)
    assert created and (tmp_path / "KILL_SWITCH").exists()            # the trader halts on existence alone
    assert first == f"{NOW.isoformat()} phone-kill: (reason not written: OSError)"
    (tmp_path / "KILL_SWITCH").unlink()
    fake = ntfy([[cmd("/kill y", "m1")]])
    run(kb, tmp_path, fake)
    [post] = fake.posts
    assert post["title"] == "KILL SWITCH TRIPPED" and "reason not written" in post["body"]


def test_constant_rate_limiting_counts_as_down(tmp_path: Path) -> None:
    kb = load()
    t = [time.time()]
    sleeps: list[float] = []

    def sleep(s: float) -> None:
        sleeps.append(s)
        t[0] += s
    opener = _scripted(*[_http_error(429, {"Retry-After": "60"})] * 50)
    cfg = kb.Config.from_env(env(tmp_path))
    assert kb.run(cfg, opener=opener, clock=lambda: t[0], sleep=sleep) == 3
    assert sum(sleeps) <= 600 + 60
