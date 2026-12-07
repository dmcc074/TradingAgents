"""Trip-only phone kill listener (specs/09 W5): an ntfy `/kill` message creates the kill-switch file. Nothing else.

    ta-killbot.service  →  /usr/bin/python3 deploy/ubuntu/ta_killbot.py

The operator's phone publishes to the `ta-cmd` topic on the self-hosted ntfy server (reachable only through
`tailscale serve`; ntfy is deny-all and only the `phone` user may write `ta-cmd`). This listener streams that topic
over loopback and understands exactly two commands:

    /kill [reason]   create the kill-switch file (O_CREAT|O_EXCL: first reason kept) and confirm on `ta-ops`
    /status          report whether the kill-switch file exists, and the listener's uptime

It can never clear the switch, change config, read the journal or place orders (I1/I2): the module contains no
delete/rename/overwrite call except the atomic replace of its own state file, and the tests check that statically.
Clearing stays local and manual: `rm /var/lib/tradingagents/KILL_SWITCH`, then restart ta-trader.

Stdlib only, so it works when the project venv is broken (I9). It exits 0 and does nothing without
TA_KILLBOT_TOKEN (I8). The token is never printed or logged (I6).
"""

from __future__ import annotations

import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import quote, urlsplit

UTC = timezone.utc
DEFAULT_URL = "http://127.0.0.1:8090"
DEFAULT_KILL_PATH = "/var/lib/tradingagents/KILL_SWITCH"
DEFAULT_STATE_DIR = "/var/lib/tradingagents/ops"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
MAX_REASON = 120
FUTURE_SKEW_S = 60          # a command stamped further ahead than this is ignored (clock skew or forgery)
NO_REASON = "no reason given"
READ_TIMEOUT_S = 120        # ntfy sends a keepalive every 45 s; a silent stream this long is dead
PUBLISH_TIMEOUT_S = 10
MAX_LINE = 65_536
BACKOFF_MIN_S, BACKOFF_MAX_S = 2, 60
CLEAN_CLOSE_SLEEP_S = 1
RETRY_AFTER_DEFAULT_S, RETRY_AFTER_MAX_S = 30, 300
SEEN_MAX = 1_000


class ConfigError(ValueError):
    """Bad configuration: the unit exits 2 so OnFailure= raises the webhook alert."""


def log(line: str) -> None:
    print(f"ta-killbot: {line}", flush=True)


# ---------------------------------------------------------------- configuration
def _check_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.hostname:
        return url.rstrip("/")
    if parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS:
        return url.rstrip("/")
    raise ConfigError("TA_NTFY_URL must be http://127.0.0.1, http://localhost or https://")


def _positive_int(env: dict[str, str], key: str, default: int) -> int:
    raw = env.get(key, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{key} must be a positive integer") from None
    if value <= 0:
        raise ConfigError(f"{key} must be a positive integer")
    return value


@dataclass(frozen=True)
class Config:
    url: str
    token: str = field(repr=False)
    kill_path: Path
    state_path: Path
    max_age_s: int = 600
    down_exit_s: int = 600
    cmd_topic: str = "ta-cmd"
    ops_topic: str = "ta-ops"

    @classmethod
    def from_env(cls, env: dict[str, str]) -> Config | None:
        token = env.get("TA_KILLBOT_TOKEN", "").strip()
        if not token:
            return None
        kill_path = Path(env.get("TA_KILL_SWITCH_PATH", "").strip() or DEFAULT_KILL_PATH)
        if not kill_path.is_absolute():
            raise ConfigError("TA_KILL_SWITCH_PATH must be absolute")
        state_dir = Path(env.get("TA_OPS_STATE_DIR", "").strip() or DEFAULT_STATE_DIR)
        if not state_dir.is_absolute():
            raise ConfigError("TA_OPS_STATE_DIR must be absolute")
        return cls(url=_check_url(env.get("TA_NTFY_URL", "").strip() or DEFAULT_URL), token=token,
                   kill_path=kill_path, state_path=state_dir / "killbot.json",
                   max_age_s=_positive_int(env, "TA_KILL_MAX_AGE_S", 600),
                   down_exit_s=_positive_int(env, "TA_NTFY_DOWN_EXIT_S", 600))


# ---------------------------------------------------------------- messages and decisions
@dataclass(frozen=True)
class Msg:
    id: str
    time: int
    event: str
    topic: str
    text: str


def parse_line(raw: bytes) -> Msg | None:
    """One NDJSON line from `GET /<topic>/json` → Msg, or None when it is not a well-formed ntfy event."""
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(obj, dict):
        return None
    mid, ts, event = obj.get("id"), obj.get("time"), obj.get("event")
    topic, text = obj.get("topic", ""), obj.get("message", "")
    if not (isinstance(mid, str) and isinstance(event, str) and isinstance(topic, str) and isinstance(text, str)):
        return None
    if not isinstance(ts, int) or isinstance(ts, bool):
        return None
    return Msg(mid, ts, event, topic, text)


@dataclass(frozen=True)
class Ignore:
    reason: str


@dataclass(frozen=True)
class Trip:
    reason: str


@dataclass(frozen=True)
class Status:
    pass


@dataclass(frozen=True)
class Unknown:
    pass


Action = Ignore | Trip | Status | Unknown


def _clean(words: list[str]) -> str:
    text = "".join(c for c in " ".join(words) if c.isprintable())
    return text[:MAX_REASON].strip()


def decide(msg: Msg, now: float, cfg: Config) -> Action:
    if msg.event != "message":
        return Ignore(f"event {msg.event}")
    if msg.topic != cfg.cmd_topic:
        return Ignore("wrong topic")
    age = now - msg.time
    if age > cfg.max_age_s:
        return Ignore(f"stale command ({int(age)} s old)")
    if age < -FUTURE_SKEW_S:
        return Ignore(f"command from the future ({int(-age)} s ahead)")
    words = msg.text.split()
    command = words[0].lower() if words else ""
    if command == "/kill":
        return Trip(_clean(words[1:]) or NO_REASON)
    if command == "/status":
        return Status()
    return Unknown()


# ---------------------------------------------------------------- the only side effect on the trading system
def trip(path: Path, reason: str, now: datetime) -> tuple[bool, str]:
    """Create the kill file atomically (same format as src.risk.kill_switch.KillSwitch.trip).

    Returns (created, first_line). An existing file is never modified, so the first reason is kept.
    """
    first = f"{now.isoformat()} phone-kill: {reason}"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        return False, read_first_line(path)
    # From here the switch IS tripped: the trader checks only that the file exists. A failed reason write (disk
    # full) must not be reported as a failed kill.
    try:
        _write_all(fd, (first + "\n").encode("utf-8"))
        os.fsync(fd)
    except OSError as exc:
        log(f"kill file created but its reason was not written ({type(exc).__name__})")
        return True, f"{now.isoformat()} phone-kill: (reason not written: {type(exc).__name__})"
    finally:
        os.close(fd)
    return True, first


def _write_all(fd: int, data: bytes) -> None:
    while data:
        data = data[os.write(fd, data):]


def read_first_line(path: Path) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.readline(500).rstrip("\r\n")
    except OSError as exc:
        return f"(unreadable: {type(exc).__name__})"


# ---------------------------------------------------------------- listener state
@dataclass(frozen=True)
class State:
    last_id: str | None
    last_time: int | None

    @classmethod
    def load(cls, path: Path) -> State:
        try:
            with open(path, encoding="utf-8") as fh:
                obj = json.load(fh)
        except FileNotFoundError:
            return cls(None, None)
        except (OSError, ValueError) as exc:
            log(f"state file unreadable ({type(exc).__name__}); starting from the max-age window")
            return cls(None, None)
        last_id, last_time = (obj.get("last_id"), obj.get("last_time")) if isinstance(obj, dict) else (0, 0)
        if (last_id is None or isinstance(last_id, str)) and (
                last_time is None or (isinstance(last_time, int) and not isinstance(last_time, bool))):
            return cls(last_id, last_time)
        log("state file malformed; starting from the max-age window")
        return cls(None, None)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"last_id": self.last_id, "last_time": self.last_time}, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)



# ---------------------------------------------------------------- HTTP (loopback ntfy)
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: it would carry the Authorization header to another URL."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


# No proxies (the server is loopback) and no redirects. https still verifies certificates (I7).
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
Opener = Callable[..., object]


def _auth(cfg: Config) -> dict[str, str]:
    return {"Authorization": f"Bearer {cfg.token}"}


def publish(cfg: Config, opener: Opener, title: str, body: str, priority: str, tags: str) -> bool:
    """POST one message to the ops topic. A failure is logged and returned; it never undoes a trip (K5)."""
    req = urllib.request.Request(f"{cfg.url}/{cfg.ops_topic}", data=body.encode("utf-8"), method="POST",
                                 headers={**_auth(cfg), "Title": title, "Priority": priority, "Tags": tags})
    try:
        with opener(req, timeout=PUBLISH_TIMEOUT_S):          # type: ignore[operator]
            return True
    except urllib.error.HTTPError as exc:
        exc.close()
        log(f"publish failed: HTTP {exc.code}")
    except (OSError, ValueError, http.client.HTTPException) as exc:
        log(f"publish failed: {type(exc).__name__}")
    return False


def _retry_after(headers: object) -> float:
    raw = getattr(headers, "get", lambda _k: None)("Retry-After")
    try:
        value = int(str(raw).strip())
    except ValueError:
        return RETRY_AFTER_DEFAULT_S
    return min(max(value, 1), RETRY_AFTER_MAX_S)


def _iso(ts: float | None) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="seconds") if ts is not None else "none"


class TripFailed(Exception):
    """Creating the kill file failed: alert loudly and exit 4 without marking the command done."""


def _act(cfg: Config, opener: Opener, action: Action, msg: Msg, now: float, started: float,
         prev_cmd: int | None) -> None:
    if isinstance(action, Ignore):
        log(f"ignored {msg.id}: {action.reason}")
    elif isinstance(action, Trip):
        try:
            created, first = trip(cfg.kill_path, action.reason, datetime.fromtimestamp(now, UTC))
        except OSError as exc:
            log(f"KILL FAILED for {msg.id}: {type(exc).__name__}")
            publish(cfg, opener, "KILL FAILED - trip it locally now",
                    f"Could not create {cfg.kill_path} ({type(exc).__name__}). Trading is NOT stopped.\n"
                    f"SSH in and run: touch {cfg.kill_path}", "5", "rotating_light,warning")
            raise TripFailed from None
        if created:
            log(f"KILL SWITCH TRIPPED by {msg.id}")
            publish(cfg, opener, "KILL SWITCH TRIPPED",
                    f"{first}\nThe trader halts on its next check. To resume: rm {cfg.kill_path} on the server, "
                    f"then restart ta-trader.", "5", "rotating_light")
        else:
            log(f"kill from {msg.id}: already tripped")
            publish(cfg, opener, "Kill switch already tripped", f"Tripped since: {first}", "4", "warning")
    elif isinstance(action, Status):
        up = max(0.0, now - started)
        state = (f"kill switch: TRIPPED\n{read_first_line(cfg.kill_path)}" if cfg.kill_path.exists()
                 else "kill switch: clear")
        log(f"status requested by {msg.id}")
        publish(cfg, opener, "TradingAgents status",
                f"{state}\nlistener up {int(up // 3600)}h{int(up % 3600 // 60):02d}m\n"
                f"previous command: {_iso(prev_cmd)}", "3", "information_source")
    else:
        log(f"unknown command ignored ({msg.id})")
        publish(cfg, opener, "Unknown command", "unknown command: only /kill and /status exist", "3", "question")


def _since(state: State, now: float, cfg: Config) -> str:
    if state.last_id and state.last_time is not None and now - state.last_time <= cfg.max_age_s:
        return state.last_id
    return str(int(now) - cfg.max_age_s)


def run(cfg: Config, *, opener: Opener | None = None, clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep) -> int:
    """Stream the command topic until a fatal error. 2 = rejected token, 3 = ntfy down too long, 4 = trip failed."""
    opener = opener or _OPENER.open
    state = State.load(cfg.state_path)
    started = last_ok = clock()
    backoff: float = BACKOFF_MIN_S
    seen: list[str] = []
    while True:
        req = urllib.request.Request(
            f"{cfg.url}/{cfg.cmd_topic}/json?since={quote(_since(state, clock(), cfg), safe='')}",
            headers=_auth(cfg))
        try:
            with opener(req, timeout=READ_TIMEOUT_S) as resp:      # type: ignore[operator]
                last_ok, backoff = clock(), BACKOFF_MIN_S
                while True:
                    raw = resp.readline(MAX_LINE)
                    if not raw:
                        break
                    last_ok = clock()
                    if not raw.strip():
                        continue
                    msg = parse_line(raw.strip())
                    if msg is None:
                        log("malformed line ignored")
                        continue
                    if msg.event != "message" or msg.id == state.last_id or msg.id in seen:
                        continue
                    now = clock()
                    _act(cfg, opener, decide(msg, now, cfg), msg, now, started, state.last_time)
                    state = State(msg.id, msg.time)
                    seen.append(msg.id)
                    del seen[:-SEEN_MAX]
                    try:
                        state.save(cfg.state_path)
                    except OSError as exc:      # disk full / permissions: keep listening; memory still dedups
                        log(f"state file not saved ({type(exc).__name__}); a restart may re-read the last "
                            f"{cfg.max_age_s} s of commands")
            log("stream closed; reconnecting")
            sleep(CLEAN_CLOSE_SLEEP_S)
            continue
        except TripFailed:
            return 4
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code in (401, 403):
                log(f"ntfy rejected the token (HTTP {exc.code}); exiting")
                return 2
            if exc.code == 429:                 # not "healthy": a stream that never opens counts as down
                if clock() - last_ok > cfg.down_exit_s:
                    log(f"rate limited for over {cfg.down_exit_s} s; exiting")
                    return 3
                delay = _retry_after(exc.headers)
                log(f"rate limited; retrying in {delay:g} s")
                sleep(delay)
                continue
            log(f"ntfy error: HTTP {exc.code}")
        except (OSError, ValueError, http.client.HTTPException) as exc:
            log(f"ntfy unreachable ({type(exc).__name__})")
        if clock() - last_ok > cfg.down_exit_s:
            log(f"ntfy unreachable for over {cfg.down_exit_s} s; exiting")
            return 3
        sleep(backoff)
        backoff = min(backoff * 2, BACKOFF_MAX_S)


def main(argv: list[str] | None = None, env: dict[str, str] | None = None) -> int:
    try:
        cfg = Config.from_env(dict(os.environ) if env is None else env)
    except ConfigError as exc:
        log(f"configuration error: {exc}")
        return 2
    if cfg is None:
        log("not configured (TA_KILLBOT_TOKEN unset); nothing to do")
        return 0
    log(f"listening on {cfg.cmd_topic}; kill file {cfg.kill_path}; max command age {cfg.max_age_s} s")
    return run(cfg)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
