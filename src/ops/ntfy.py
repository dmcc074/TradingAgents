"""Shared ntfy publish client for the ops jobs (specs/12 T1): the daily digest and the W8 trade notifier.

Stdlib only. The rules both callers rely on:
- the server URL is loopback http (the local ntfy) or https; nothing else is accepted;
- the token travels only as ``Authorization: Bearer`` to that URL. Redirects are never followed and proxies from
  the environment are ignored, so it can never be carried to another host;
- 401/403 is reported as ``"rejected"`` (a revoked token: a long-running caller should stop and alert); any other
  4xx except 408/429 as ``"invalid"`` (this exact request can never succeed: skip it); every other failure as
  ``"failed"`` (retry later);
- the token is never printed. Failures are logged as an HTTP status or an exception TYPE only.
"""

from __future__ import annotations

import http.client
import unicodedata
import urllib.error
import urllib.request
from typing import Literal
from urllib.parse import urlsplit

SendResult = Literal["ok", "rejected", "invalid", "failed"]

LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
SEND_TIMEOUT_S = 15


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:   # never carry the token elsewhere
        return None


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def check_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.username is not None or parts.password is not None:     # credentials in a URL end up in logs
        raise ValueError("TA_NTFY_URL must not contain credentials (the token goes in its own variable)")
    if (parts.scheme == "https" and parts.hostname) or (parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS):
        return url.rstrip("/")
    raise ValueError("TA_NTFY_URL must be http://127.0.0.1, http://localhost or https://")


def ascii_title(title: str) -> str:
    """Titles are HTTP headers (sent as Latin-1 by urllib); keep them plain ASCII so a symbol can never crash a send."""
    return unicodedata.normalize("NFKD", title).encode("ascii", "replace").decode("ascii")


def publish(topic_url: str, token: str, title: str, text: str, priority: str, *, tags: str = "",
            log_prefix: str = "ta-ops") -> SendResult:
    headers = {"Authorization": f"Bearer {token}", "Title": ascii_title(title), "Priority": priority}
    if tags:
        headers["Tags"] = tags
    req = urllib.request.Request(topic_url, data=text.encode("utf-8"), method="POST", headers=headers)
    try:
        with OPENER.open(req, timeout=SEND_TIMEOUT_S):
            return "ok"
    except urllib.error.HTTPError as exc:
        exc.close()
        print(f"{log_prefix}: send failed: HTTP {exc.code}")
        if exc.code in (401, 403):
            return "rejected"
        return "invalid" if 400 <= exc.code < 500 and exc.code not in (408, 429) else "failed"
    except (OSError, ValueError, http.client.HTTPException) as exc:
        print(f"{log_prefix}: send failed: {type(exc).__name__}")
    return "failed"
