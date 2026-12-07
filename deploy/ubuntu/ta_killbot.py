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

import json
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

UTC = timezone.utc
DEFAULT_URL = "http://127.0.0.1:8090"
DEFAULT_KILL_PATH = "/var/lib/tradingagents/KILL_SWITCH"
DEFAULT_STATE_DIR = "/var/lib/tradingagents/ops"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
MAX_REASON = 120
FUTURE_SKEW_S = 60          # a command stamped further ahead than this is ignored (clock skew or forgery)
NO_REASON = "no reason given"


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
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(first + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return True, first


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


if __name__ == "__main__":
    sys.exit(0)
