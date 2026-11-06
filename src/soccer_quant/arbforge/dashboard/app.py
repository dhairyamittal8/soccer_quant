"""Read-only local dashboard server (stdlib `http.server`, no dependencies).

- Binds to loopback only. Any other host is refused, so the page and the
  ledger behind it are never exposed on a network.
- GET only. Every other method returns 405. There are no forms, buttons, or
  endpoints that place, modify, or log anything.
- Routes: `/` serves the page and `/api/state` serves JSON (see `state.py`).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.dashboard.state import build_state
from soccer_quant.arbforge.db import connect, utc_now

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _page() -> bytes:
    return (
        resources.files("soccer_quant.arbforge.dashboard")
        .joinpath("static/index.html")
        .read_bytes()
    )


def make_handler(
    settings: ArbForgeSettings, *, clock: Callable[[], datetime] = utc_now
) -> type[BaseHTTPRequestHandler]:
    page = _page()

    class Handler(BaseHTTPRequestHandler):
        server_version = "ArbForgeDashboard/1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            """Silence per-request logging."""

        def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'self' 'unsafe-inline'; "
                "style-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:",
            )
            self.end_headers()
            self.wfile.write(body)

        def _host_ok(self) -> bool:
            """DNS-rebinding guard: a hostile page that resolves its own name to
            127.0.0.1 sends its own Host header. Serve loopback names only."""
            address = self.server.server_address
            port = address[1] if isinstance(address, tuple) else 0
            host = (self.headers.get("Host") or "").strip().lower()
            return host in {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}

        def do_GET(self) -> None:
            if not self._host_ok():
                self._send(HTTPStatus.FORBIDDEN, b"loopback host names only", "text/plain")
                return
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                self._send(HTTPStatus.OK, page, "text/html; charset=utf-8")
            elif path == "/api/state":
                conn = connect(settings.db_path)
                try:
                    state = build_state(conn, settings, now=clock())
                finally:
                    conn.close()
                body = json.dumps(state).encode()
                self._send(HTTPStatus.OK, body, "application/json")
            else:
                self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")

        def _refuse(self) -> None:
            self._send(HTTPStatus.METHOD_NOT_ALLOWED, b"read-only dashboard", "text/plain")

        do_POST = do_PUT = do_PATCH = do_DELETE = _refuse

    return Handler


def make_server(
    settings: ArbForgeSettings,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    clock: Callable[[], datetime] = utc_now,
) -> ThreadingHTTPServer:
    if host not in LOOPBACK_HOSTS:
        raise ValueError(f"dashboard binds to loopback only, refusing host {host!r}")
    return ThreadingHTTPServer((host, port), make_handler(settings, clock=clock))
