"""Read-only monitoring dashboard: one FastAPI process, one uvicorn worker, loopback only.

    python -m src.dashboard            # http://127.0.0.1:8080  (DASHBOARD_HOST / DASHBOARD_PORT in .env)

Endpoints (GET only): ``/`` (static page), ``/api/health``, ``/api/dashboard``. The dashboard has no
authentication, so it refuses to bind anything but a loopback address; reach it remotely over an SSH tunnel
(``ssh -L 8080:127.0.0.1:8080 server``). Host-header checking blocks DNS-rebinding reads from a browser.

It never imports the execution, risk, reflex or trader packages (enforced by tests/test_dashboard.py), and it
opens every data source read-only (see reader.py).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from src.common.config import project_root, read_dotenv
from src.common.errors import ConfigError
from src.dashboard.reader import CachedReader, DashboardReader, load_config

STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
DEFAULT_HOST, DEFAULT_PORT = "127.0.0.1", 8080
_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; "
        "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


@dataclass(frozen=True)
class ServerSettings:
    host: str
    port: int


def server_settings(env: Mapping[str, str]) -> ServerSettings:
    host = (env.get("DASHBOARD_HOST") or DEFAULT_HOST).strip()
    if host not in LOOPBACK_HOSTS:
        raise ConfigError(f"DASHBOARD_HOST must be a loopback address {LOOPBACK_HOSTS} (got {host!r}): the "
                          "dashboard has no authentication; use an SSH tunnel for remote access")
    raw_port = (env.get("DASHBOARD_PORT") or str(DEFAULT_PORT)).strip()
    try:
        port = int(raw_port)
    except ValueError:
        raise ConfigError(f"DASHBOARD_PORT must be an integer (got {raw_port!r})") from None
    if not 1024 <= port <= 65535:
        raise ConfigError(f"DASHBOARD_PORT must be in 1024..65535 (got {port})")
    return ServerSettings(host=host, port=port)


def merged_env(root: Path) -> dict[str, str]:
    """``.env`` under the project root, overridden by the process environment (same precedence as the trader)."""
    return {**read_dotenv(root / ".env"), **os.environ}


def create_app(reader: DashboardReader, *, cache_ttl_s: float = 2.0,
               allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost")) -> FastAPI:
    cached = CachedReader(reader, ttl_s=cache_ttl_s)
    index_html = STATIC_INDEX.read_bytes()
    app = FastAPI(title="TradingAgents dashboard", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts))

    @app.middleware("http")
    async def _headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        resp: Response = await call_next(request)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Content-Security-Policy"] = _CSP
        return resp

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(index_html)

    @app.get("/favicon.ico")
    def favicon() -> Response:
        return Response(status_code=204)             # no icon: keeps the browser console free of a 404 per load

    @app.get("/api/health")
    def health() -> JSONResponse:
        return JSONResponse(reader.health())

    @app.get("/api/dashboard")
    def dashboard() -> JSONResponse:
        return JSONResponse(cached.snapshot())

    return app


def main() -> int:
    import uvicorn

    root = project_root()
    env = merged_env(root)
    srv = server_settings(env)
    app = create_app(DashboardReader(load_config(env, root)))
    uvicorn.run(app, host=srv.host, port=srv.port, workers=1, access_log=False, log_level="warning",
                server_header=False, proxy_headers=False, lifespan="off")
    return 0
