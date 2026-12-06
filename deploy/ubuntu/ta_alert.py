"""OnFailure= alert for the TradingAgents units: post "<unit> failed" + recent log lines to a webhook.

    ta-alert@<unit>.service  →  python deploy/ubuntu/ta_alert.py <unit>

Stdlib only, so it works even when the project venv is broken. It does nothing and exits 0 when ALERT_WEBHOOK_URL
is unset: alerting is opt-in, and the operator chooses the channel. ALERT_FORMAT=text (default) posts a plain-text
body (e.g. ntfy); ALERT_FORMAT=json posts {"text": ..., "content": ...} (Slack/Discord-style webhooks).
The URL usually embeds a token, so it is never printed or logged.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import urllib.request

TIMEOUT_S = 10
LOG_LINES = 20
MAX_BODY = 3500          # stay under common webhook limits (Discord: 2000 chars per content; trimmed below)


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


def main(argv: list[str] | None = None, env: dict[str, str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    env = dict(os.environ) if env is None else env
    if len(argv) != 1:
        print("usage: ta_alert.py <unit>", file=sys.stderr)
        return 2
    unit = argv[0]
    url = env.get("ALERT_WEBHOOK_URL", "").strip()
    if not url:
        print(f"alert for {unit}: ALERT_WEBHOOK_URL not set; nothing sent")
        return 0
    if not url.startswith("https://"):
        print("alert: ALERT_WEBHOOK_URL must be an https:// URL; nothing sent", file=sys.stderr)
        return 2
    fmt = env.get("ALERT_FORMAT", "text").strip().lower()
    logs = _run(["journalctl", "-u", unit, "-n", str(LOG_LINES), "--no-pager", "-o", "short-iso"])
    msg = build_message(unit, unit_summary(unit), logs, socket.gethostname())
    try:
        status = post(url, msg, "json" if fmt == "json" else "text")
    except OSError as exc:                 # URLError/HTTPError are OSError subclasses; the URL is not echoed
        print(f"alert for {unit}: webhook POST failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    print(f"alert for {unit}: sent (HTTP {status})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
