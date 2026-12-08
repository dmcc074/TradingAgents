"""OnFailure= alert for the TradingAgents units: post "<unit> failed" + recent log lines to the operator.

    ta-alert@<unit>.service  →  python deploy/ubuntu/ta_alert.py <unit>

Stdlib only, so it works even when the project venv is broken. Two opt-in channels; with neither set it does
nothing and exits 0:
- ``ALERT_WEBHOOK_URL`` (https only). ALERT_FORMAT=text (default) posts plain text; json posts
  {"text": ..., "content": ...} (Slack/Discord-style). The URL usually embeds a token, so it is never printed.
- ``TA_ALERT_TOKEN`` (specs/18 C): the self-hosted ntfy (``TA_NTFY_URL``, loopback http or https) topic
  ``TA_ALERT_TOPIC`` (default ta-ops), Bearer token, Priority high. No proxies, no redirects (as ta_killbot).
Every configured channel is tried. Exit 0 = all sent (or none configured), 1 = a send failed, 2 = a channel is
misconfigured (the valid one is still sent).
"""

from __future__ import annotations

import http.client
import json
import os
import re
import socket
import subprocess
import sys
import unicodedata
import urllib.request
from typing import Callable
from urllib.parse import urlsplit

TIMEOUT_S = 10
LOG_LINES = 20
MAX_BODY = 3500          # stay under common webhook limits (Discord: 2000 chars per content; trimmed below)
DEFAULT_NTFY_URL = "http://127.0.0.1:8090"
DEFAULT_TOPIC = "ta-ops"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
TOPIC_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
NTFY_MAX_BYTES = 4000   # ntfy's message limit is 4096 bytes; MAX_BODY counts characters, logs can be multibyte


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: it would carry the Authorization header to another URL."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


# No proxies (the server is loopback) and no redirects. https still verifies certificates.
_OPENER_HANDLERS = (urllib.request.ProxyHandler({}), _NoRedirect())
_OPENER = urllib.request.build_opener(*_OPENER_HANDLERS)


def _run(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_S, check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return f"({cmd[0]} unavailable: {exc!r})"


def unit_summary(unit: str) -> str:
    """Result/exit status from systemd, e.g. 'Result=exit-code ExecMainStatus=1'."""
    return " ".join(_run(["systemctl", "show", unit, "-p", "Result", "-p", "ExecMainStatus"]).split())


def build_message(unit: str, summary: str, logs: str, host: str) -> str:
    head = f"[TradingAgents] {unit} failed on {host} ({summary or 'status unknown'})"
    body = f"{head}\n\nLast {LOG_LINES} log lines:\n{logs or '(none)'}"
    if len(body) > MAX_BODY:
        body = body[:MAX_BODY - 15] + "\n...(truncated)"
    return body


def post(url: str, message: str, fmt: str) -> int:
    if fmt == "json":
        data = json.dumps({"text": message, "content": message[:1990]}).encode()
        ctype = "application/json"
    else:
        data, ctype = message.encode(), "text/plain; charset=utf-8"
    req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": ctype})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:      # default TLS verification, never disabled
        return resp.status


def check_ntfy_url(url: str) -> str:
    """https://host[:port] or http://127.0.0.1|localhost[:port]; no userinfo, path, query or fragment, which would
    otherwise misdeliver the alert silently."""
    url = url.strip().rstrip("/")
    parts = urlsplit(url)
    plain = not (parts.username or parts.password or "@" in parts.netloc or "\\" in url
                 or parts.path or parts.query or parts.fragment)
    if plain and ((parts.scheme == "https" and parts.hostname)
                  or (parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS)):
        return url
    raise ValueError("TA_NTFY_URL must be http://127.0.0.1[:port], http://localhost[:port] or https://host[:port]")


def check_topic(topic: str) -> str:
    if not TOPIC_RE.fullmatch(topic):
        raise ValueError("TA_ALERT_TOPIC must be 1-64 letters, digits, '-' or '_'")
    return topic


def ascii_title(title: str) -> str:
    """Titles are HTTP headers (sent as Latin-1); keep them plain ASCII so a symbol can never crash a send."""
    return unicodedata.normalize("NFKD", title).encode("ascii", "replace").decode("ascii")


def post_ntfy(base: str, topic: str, token: str, title: str, message: str) -> int:
    data = message.encode("utf-8")[:NTFY_MAX_BYTES].decode("utf-8", "ignore").encode("utf-8")
    req = urllib.request.Request(f"{base}/{topic}", data=data, method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Title": ascii_title(title),
                                          "Priority": "high", "Tags": "rotating_light"})
    with _OPENER.open(req, timeout=TIMEOUT_S) as resp:
        return resp.status


def main(argv: list[str] | None = None, env: dict[str, str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    env = dict(os.environ) if env is None else env
    if len(argv) != 1:
        print("usage: ta_alert.py <unit>", file=sys.stderr)
        return 2
    unit = argv[0]
    url = env.get("ALERT_WEBHOOK_URL", "").strip()
    token = env.get("TA_ALERT_TOKEN", "").strip()
    if not url and not token:
        print(f"alert for {unit}: no channel set (ALERT_WEBHOOK_URL, TA_ALERT_TOKEN); nothing sent")
        return 0
    code = 0
    sends: list[tuple[str, Callable[[str], int]]] = []
    if url:
        if url.startswith("https://"):
            fmt = "json" if env.get("ALERT_FORMAT", "text").strip().lower() == "json" else "text"
            sends.append(("webhook", lambda m: post(url, m, fmt)))
        else:
            print("alert: ALERT_WEBHOOK_URL must be an https:// URL; webhook not sent", file=sys.stderr)
            code = 2
    if token:
        try:
            base = check_ntfy_url(env.get("TA_NTFY_URL", DEFAULT_NTFY_URL))
            topic = check_topic(env.get("TA_ALERT_TOPIC", DEFAULT_TOPIC).strip())
        except ValueError as exc:
            print(f"alert: {exc}; ntfy not sent", file=sys.stderr)
            code = 2
        else:
            sends.append((f"ntfy topic {topic}",
                          lambda m: post_ntfy(base, topic, token, f"{unit} FAILED", m)))
    if not sends:
        return code
    logs = _run(["journalctl", "-u", unit, "-n", str(LOG_LINES), "--no-pager", "-o", "short-iso"])
    msg = build_message(unit, unit_summary(unit), logs, socket.gethostname())
    for label, send in sends:
        try:
            status = send(msg)
        except (OSError, ValueError, http.client.HTTPException) as exc:  # URLError/HTTPError are OSError; no URL echoed
            print(f"alert for {unit}: {label} failed: {type(exc).__name__}", file=sys.stderr)
            code = code or 1
            continue
        print(f"alert for {unit}: {label} sent (HTTP {status})")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
