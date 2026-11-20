"""The admin page's HTTP server: standard library only, loopback only.

Read endpoints are GET. The one state-changing endpoint records a decision and accepts only POST
from the page's own origin, so another site open in the browser cannot record one. Every response
carries a restrictive Content-Security-Policy, and JSON bodies escape `<`, `>` and `&`.
"""

import json
import re
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from back_office.admin.decisions import Choice
from back_office.admin.service import (
    AdminService,
    DecisionRefusedError,
    NotFoundError,
)

LOOPBACK_ADDRESS = "127.0.0.1"
DEFAULT_PORT = 8765
STATIC_DIR = Path(__file__).parent / "static"
MAX_BODY_BYTES = 4096
DEFAULT_LOG_LIMIT = 200
MAX_LOG_LIMIT = 500

CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self'",
        "connect-src 'self'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'none'",
    ]
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
}
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
}
_DECISION_PATH = re.compile(r"^/api/tasks/(?P<task_id>[^/]+)/decision$")
_TASK_PATH = re.compile(r"^/api/tasks/(?P<task_id>[^/]+)$")


class BindAddressError(ValueError):
    """The admin page may only listen on 127.0.0.1."""


def check_bind_address(host: str) -> str:
    """The only bind address is the IPv4 loopback address. Anything else is refused in code."""
    if host != LOOPBACK_ADDRESS:
        raise BindAddressError(
            f"the admin page only binds to {LOOPBACK_ADDRESS}, not {host!r}: "
            "it has no login, so it must never be reachable from the network"
        )
    return host


def dumps_json(data: Any) -> bytes:
    """JSON as ASCII with `<`, `>` and `&` escaped, so a body can never read as markup."""
    text = json.dumps(data, ensure_ascii=True, separators=(",", ":"))
    return (
        text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026").encode("ascii")
    )


def static_files() -> dict[str, Path]:
    return {p.name: p for p in STATIC_DIR.iterdir() if p.suffix in CONTENT_TYPES}


class AdminServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self, service: AdminService, *, port: int = DEFAULT_PORT, host: str = LOOPBACK_ADDRESS
    ) -> None:
        super().__init__((check_bind_address(host), port), AdminHandler)
        # Belt and braces: whatever the socket really bound to must be the loopback address.
        if self.server_address[0] != LOOPBACK_ADDRESS:
            self.server_close()
            raise BindAddressError(f"bound to {self.server_address[0]!r}, not {LOOPBACK_ADDRESS}")
        self.service = service
        self.files = static_files()

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    @property
    def allowed_hosts(self) -> frozenset[str]:
        """The Host values a browser sends when it really reached this server."""
        return frozenset({f"{LOOPBACK_ADDRESS}:{self.port}", f"localhost:{self.port}"})


class AdminHandler(BaseHTTPRequestHandler):
    server: AdminServer
    server_version = "back-office-admin"
    sys_version = ""

    def version_string(self) -> str:
        return self.server_version

    # ---- plumbing ----------------------------------------------------------------------

    def log_message(self, format: str, *args: Any) -> None:
        """Polling would flood the terminal, so successful requests are not logged."""

    def _send(self, status: int, body: bytes, content_type: str, **headers: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in {**SECURITY_HEADERS, **headers}.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: Any, status: int = HTTPStatus.OK) -> None:
        self._send(status, dumps_json(data), "application/json")

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message}, status)

    # ---- request checks ----------------------------------------------------------------

    def _host_ok(self) -> bool:
        """Refusing unknown Host values defeats DNS rebinding for reads as well as writes."""
        return self.headers.get("Host", "") in self.server.allowed_hosts

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if origin != f"http://{self.headers.get('Host', '')}":
            return False
        return self.headers.get("Sec-Fetch-Site", "same-origin") == "same-origin"

    # ---- methods -----------------------------------------------------------------------

    def do_GET(self) -> None:
        if not self._host_ok():
            self._error(HTTPStatus.FORBIDDEN, "unexpected Host header")
            return
        self._guarded(self._route_get)

    def do_POST(self) -> None:
        if not self._host_ok():
            self._error(HTTPStatus.FORBIDDEN, "unexpected Host header")
            return
        if not self._origin_ok():
            self._error(HTTPStatus.FORBIDDEN, "decisions are accepted only from the page itself")
            return
        self._guarded(self._route_post)

    def _method_not_allowed(self) -> None:
        self._send(
            HTTPStatus.METHOD_NOT_ALLOWED,
            dumps_json({"error": "method not allowed"}),
            "application/json",
            Allow="GET, POST",
        )

    do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = _method_not_allowed

    def _guarded(self, route: Any) -> None:
        try:
            route()
        except NotFoundError as exc:
            self._error(HTTPStatus.NOT_FOUND, str(exc))
        except Exception as exc:  # the page must keep serving after a bug
            print(f"admin: error handling {self.path}: {exc!r}", file=sys.stderr)
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "internal error")

    # ---- routes ------------------------------------------------------------------------

    def _route_get(self) -> None:
        url = urlsplit(self.path)
        path = url.path
        service = self.server.service
        if path == "/api/overview":
            self._json(service.overview())
        elif match := _TASK_PATH.match(path):
            self._json(service.task_detail(match["task_id"]))
        elif path == "/api/logs":
            self._route_logs(parse_qs(url.query))
        elif path == "/":
            self._static("index.html")
        elif path.startswith("/static/"):
            self._static(path.removeprefix("/static/"))
        else:
            self._error(HTTPStatus.NOT_FOUND, "not found")

    def _route_logs(self, query: dict[str, list[str]]) -> None:
        raw = query.get("limit", [str(DEFAULT_LOG_LIMIT)])[0]
        if not raw.isascii() or not raw.isdigit() or not 1 <= int(raw) <= MAX_LOG_LIMIT:
            self._error(HTTPStatus.BAD_REQUEST, f"limit must be between 1 and {MAX_LOG_LIMIT}")
            return
        self._json(self.server.service.logs(int(raw)))

    def _static(self, name: str) -> None:
        file = self.server.files.get(name)  # a fixed set of names: no path is ever joined
        if file is None:
            self._error(HTTPStatus.NOT_FOUND, "not found")
            return
        self._send(HTTPStatus.OK, file.read_bytes(), CONTENT_TYPES[file.suffix])

    def _route_post(self) -> None:
        match = _DECISION_PATH.match(urlsplit(self.path).path)
        if match is None:
            self._error(HTTPStatus.NOT_FOUND, "not found")
            return
        body = self._read_json_body()
        if body is None:
            return
        try:
            choice = Choice(body["choice"])
            request_id = body["request_id"]
            if not isinstance(request_id, str) or not request_id or len(body) != 2:
                raise ValueError
        except KeyError, ValueError, TypeError:
            self._error(
                HTTPStatus.BAD_REQUEST,
                'send {"choice": "approve" or "reject", "request_id": "<the request id>"}',
            )
            return
        try:
            decision = self.server.service.decide(match["task_id"], choice, request_id)
        except DecisionRefusedError as exc:
            self._error(HTTPStatus.CONFLICT, str(exc))
            return
        self._json(
            {
                "task_id": decision.task_id,
                "request_id": decision.request_id,
                "choice": decision.choice.value,
                "timestamp": decision.timestamp,
            },
            HTTPStatus.CREATED,
        )

    def _read_json_body(self) -> dict[str, Any] | None:
        """The parsed JSON object, or None after an error response has been sent."""
        if self.headers.get_content_type() != "application/json":
            self._error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "send application/json")
            return None
        length = self.headers.get("Content-Length", "")
        if not length.isascii() or not length.isdigit():
            self._error(HTTPStatus.LENGTH_REQUIRED, "Content-Length is required")
            return None
        if int(length) > MAX_BODY_BYTES:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "body too large")
            return None
        try:
            body = json.loads(self.rfile.read(int(length)))
        except ValueError:
            body = None
        if not isinstance(body, dict):
            self._error(HTTPStatus.BAD_REQUEST, "the body must be a JSON object")
            return None
        return body
