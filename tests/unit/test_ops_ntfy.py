"""Shared ntfy publish client (src/ops/ntfy.py; specs/12 T1).

One publish path for the daily digest and the W8 trade notifier: loopback-http or https only, Bearer token, no
redirects (the token is never carried to another host), no proxies from the environment, 401/403 reported as
"rejected" so a long-running caller can stop, and the token never printed. Uses a real HTTP server on 127.0.0.1.
"""

from __future__ import annotations

import ast
import http.client
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

import pytest

from tests.conftest import impl

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "tk_ntfysharedtokenvalue00000000"


def nt():
    return impl("src.ops.ntfy")


# ---------------------------------------------------------------- a tiny local ntfy stand-in
class _Server:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.status = 200
        self.location: str | None = None
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self) -> None:                       # noqa: N802 (stdlib API)
                n = int(self.headers.get("Content-Length") or 0)
                outer.requests.append({"path": self.path, "headers": dict(self.headers.items()),
                                       "body": self.rfile.read(n)})
                self.send_response(outer.status)
                if outer.location:
                    self.send_header("Location", outer.location)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            do_GET = do_POST                                  # a followed redirect would arrive as GET or POST

            def log_message(self, *args: Any) -> None:
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server() -> Iterator[_Server]:
    s = _Server()
    yield s
    s.close()


# ---------------------------------------------------------------- check_url
@pytest.mark.parametrize("url,expected", [
    ("http://127.0.0.1:8090", "http://127.0.0.1:8090"),
    ("http://localhost:8090/", "http://localhost:8090"),
    ("https://box.tailnet.ts.net", "https://box.tailnet.ts.net"),
])
def test_check_url_accepts_loopback_http_and_https(url: str, expected: str) -> None:
    assert nt().check_url(url) == expected


@pytest.mark.parametrize("url", ["http://example.com", "http://10.0.0.5:8090", "ftp://127.0.0.1", "", "https://",
                                 "https://user:pass@box.tailnet.ts.net", "http://tk_x@127.0.0.1:8090"])
def test_check_url_rejects_everything_else(url: str) -> None:
    with pytest.raises(ValueError):
        nt().check_url(url)


# ---------------------------------------------------------------- publish
def test_publish_posts_title_priority_tags_and_bearer_token(server: _Server) -> None:
    res = nt().publish(f"{server.url}/ta-trades", TOKEN, "PAPER - BTC LONG opened", "0.01 @ 1.0 · fee $0", "3",
                       tags="chart_with_upwards_trend", log_prefix="ta-tradebot")
    assert res == "ok"
    (req,) = server.requests
    assert req["path"] == "/ta-trades"
    assert req["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert req["headers"]["Title"] == "PAPER - BTC LONG opened"
    assert req["headers"]["Priority"] == "3"
    assert req["headers"]["Tags"] == "chart_with_upwards_trend"
    assert req["body"].decode("utf-8") == "0.01 @ 1.0 · fee $0"


def test_publish_sends_no_tags_header_when_none_given(server: _Server) -> None:
    assert nt().publish(f"{server.url}/ta-ops", TOKEN, "t", "b", "3") == "ok"
    assert "Tags" not in server.requests[0]["headers"]


def test_publish_makes_a_non_ascii_title_ascii(server: _Server) -> None:
    # urllib sends headers as Latin-1; a stray character must never turn into a crash in a 24/7 loop
    assert nt().publish(f"{server.url}/ta-ops", TOKEN, "BTC · closed €", "b", "3") == "ok"
    title = server.requests[0]["headers"]["Title"]
    assert title.isascii() and title.startswith("BTC ") and "closed" in title


@pytest.mark.parametrize("status", [401, 403])
def test_publish_reports_auth_failure_as_rejected(server: _Server, status: int) -> None:
    server.status = status
    assert nt().publish(f"{server.url}/ta-trades", TOKEN, "t", "b", "3") == "rejected"


@pytest.mark.parametrize("status", [400, 404, 413])
def test_publish_reports_a_permanent_client_error_as_invalid(server: _Server, status: int) -> None:
    server.status = status
    assert nt().publish(f"{server.url}/ta-trades", TOKEN, "t", "b", "3") == "invalid"


@pytest.mark.parametrize("status", [408, 429, 500, 502])
def test_publish_reports_other_http_errors_as_failed(server: _Server, status: int) -> None:
    server.status = status
    assert nt().publish(f"{server.url}/ta-trades", TOKEN, "t", "b", "3") == "failed"


def test_publish_never_follows_a_redirect(server: _Server) -> None:
    server.status, server.location = 302, f"{server.url}/elsewhere"
    assert nt().publish(f"{server.url}/ta-trades", TOKEN, "t", "b", "3") == "failed"
    assert [r["path"] for r in server.requests] == ["/ta-trades"]        # the token never went to /elsewhere


def test_publish_ignores_proxy_environment(server: _Server, monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY"):
        monkeypatch.setenv(k, "http://127.0.0.1:9")              # a dead proxy: using it would fail the send
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    assert nt().publish(f"{server.url}/ta-trades", TOKEN, "t", "b", "3") == "ok"


def test_publish_connection_refused_is_failed() -> None:
    s = _Server()
    url = s.url
    s.close()                                                    # nothing listens on that port any more
    assert nt().publish(f"{url}/ta-trades", TOKEN, "t", "b", "3") == "failed"


def test_publish_survives_http_protocol_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    n = nt()

    def bad(req: Any, timeout: float) -> Any:
        raise http.client.BadStatusLine("x")                    # an HTTPException that is not an OSError
    monkeypatch.setattr(n.OPENER, "open", bad)
    assert n.publish("http://127.0.0.1:8090/ta-trades", TOKEN, "t", "b", "3") == "failed"


def test_failures_log_prefix_and_type_but_never_the_token(server: _Server, capsys: pytest.CaptureFixture[str]) -> None:
    n = nt()
    server.status = 401
    n.publish(f"{server.url}/ta-trades", TOKEN, "t", "b", "3", log_prefix="ta-tradebot")
    server.status = 500
    n.publish(f"{server.url}/ta-trades", TOKEN, "t", "b", "3", log_prefix="ta-tradebot")
    n.publish("http://127.0.0.1:9/ta-trades", TOKEN, "t", "b", "3", log_prefix="ta-tradebot")
    out = capsys.readouterr()
    text = out.out + out.err
    assert TOKEN not in text and "tk_" not in text
    assert text.count("ta-tradebot: send failed") == 3
    assert "HTTP 401" in text and "HTTP 500" in text


# ---------------------------------------------------------------- the digest uses the shared client
def test_digest_uses_the_shared_client() -> None:
    n, d = nt(), impl("src.ops.digest")
    assert d._OPENER is n.OPENER and d.check_url is n.check_url


def test_ntfy_module_is_stdlib_only() -> None:
    tree = ast.parse((ROOT / "src" / "ops" / "ntfy.py").read_text(encoding="utf-8"))
    mods = {a.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for a in node.names}
    mods |= {node.module.split(".")[0] for node in ast.walk(tree)
             if isinstance(node, ast.ImportFrom) and node.module and node.level == 0}
    assert mods <= {"__future__", "http", "typing", "urllib", "unicodedata"}, mods
