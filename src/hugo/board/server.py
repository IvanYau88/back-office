"""The private board's web server: standard library only, on this machine only.

- It listens on 127.0.0.1, or on this machine's Tailscale address when the owner turned that
  on (`config.check_board_address`), never on a wildcard or a LAN address.
- Every page but the sign-in page needs a session, which only the board token from `.env`
  opens (compared in constant time). Sessions live in memory, so a restart signs out.
- The `Host` header must name the address the board listens on, so a web page elsewhere
  cannot reach it through a DNS trick. A POST must carry its session's CSRF token, and come
  from the board's own origin when the browser says where it came from.
- Approve and Reject call `runtime/actions.py`, the same code as `hugo actions`, with all of
  6c's checks. Nothing here moves mail, calls the model, or talks to Discord.
- Responses forbid scripts, frames, other origins, caching, and referrers.
"""

import hmac
import re
import secrets
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from hugo.board.page import board_page, login_page
from hugo.board.views import board
from hugo.brain.db import BrainError
from hugo.brain.store import Brain
from hugo.config import AppConfig, check_board_address
from hugo.mail.policy import MailPolicyError
from hugo.runtime.actions import approve, reject
from hugo.runtime.store import RUNTIME_SKILL, mark_shown, outbox
from hugo.secret import Secret

MIN_TOKEN = 32
COOKIE = "hugo_board"
SESSION_SECONDS = 12 * 3600
MAX_SESSIONS = 20
MAX_BODY = 4096
FAILURES_ALLOWED = 5  # wrong tokens per minute before sign-in pauses for a minute
CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'none'",
        "style-src 'self'",
        "img-src 'self'",
        "form-action 'self'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
    ]
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
}
_ACTION = re.compile(r"/actions/(?P<id>[1-9]\d{0,9})/(?P<what>approve|reject)")
_TS_NAME = re.compile(r"[a-z0-9-]+\.[a-z0-9-]+\.ts\.net")


class BoardTokenError(Exception):
    """The board has no usable token in `.env`."""


def check_token(token: Secret | None) -> Secret:
    if token is None:
        raise BoardTokenError("no HUGO_BOARD_TOKEN in .env: run hugo board token --new")
    if len(token.reveal()) < MIN_TOKEN:
        raise BoardTokenError(f"HUGO_BOARD_TOKEN must be at least {MIN_TOKEN} characters")
    return token


def new_token() -> str:
    return secrets.token_urlsafe(32)


@dataclass
class Session:
    csrf: str
    created: float
    flash: tuple[str, str] | None = None


@dataclass
class BoardApp:
    """Everything a request needs. Each request runs on its own thread, so one slow or idle
    client cannot hold the board up, and opens its own connection to `state.db`."""

    db_path: Path
    config: AppConfig
    token: Secret
    clock: Callable[[], datetime]
    after_run: Callable[[Brain], object] | None = None
    monotonic: Callable[[], float] = time.monotonic
    sessions: dict[str, Session] = field(default_factory=dict)
    failures: list[float] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    @contextmanager
    def brain(self) -> Iterator[Brain]:
        brain = Brain.open(self.db_path, after_run=self.after_run)
        try:
            yield brain
        finally:
            brain.close()

    def allowed_hosts(self) -> set[str]:
        listen, port = self.config.board.listen, self.config.board.port
        hosts = {f"{listen}:{port}"}
        if listen == "127.0.0.1":
            hosts.add(f"localhost:{port}")
        return hosts

    def host_ok(self, host: str | None) -> bool:
        if not host:
            return False
        host = host.strip().lower()
        if host in self.allowed_hosts():
            return True
        name, _, port = host.rpartition(":")
        return (
            self.config.board.tailscale
            and port == str(self.config.board.port)
            and _TS_NAME.fullmatch(name) is not None
        )

    def session(self, sid: str | None) -> Session | None:
        if not sid:
            return None
        with self.lock:
            now = self.monotonic()
            for key, value in list(self.sessions.items()):
                if now - value.created > SESSION_SECONDS:
                    del self.sessions[key]
            return self.sessions.get(sid)

    def sign_out(self, sid: str | None) -> None:
        with self.lock:
            self.sessions.pop(sid or "", None)

    def sign_in(self, offered: str) -> str | None:
        """A new session id if `offered` is the token, else None."""
        with self.lock:
            return self._sign_in(offered)

    def _sign_in(self, offered: str) -> str | None:
        now = self.monotonic()
        self.failures = [t for t in self.failures if now - t < 60]
        if len(self.failures) >= FAILURES_ALLOWED:
            return None
        if not hmac.compare_digest(offered.encode("utf-8"), self.token.reveal().encode("utf-8")):
            self.failures.append(now)
            return None
        if len(self.sessions) >= MAX_SESSIONS:
            oldest = min(self.sessions, key=lambda k: self.sessions[k].created)
            del self.sessions[oldest]
        sid = secrets.token_urlsafe(32)
        self.sessions[sid] = Session(csrf=secrets.token_urlsafe(32), created=now)
        return sid

    def locked(self) -> bool:
        now = self.monotonic()
        with self.lock:
            return len([t for t in self.failures if now - t < 60]) >= FAILURES_ALLOWED


def make_handler(app: BoardApp) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "Hugo"
        sys_version = ""
        timeout = 15

        def log_message(self, format: str, *args: Any) -> None:
            # Method, path, and status only: never a query, a cookie, or a body.
            print(
                f"{self.command} {self.path.split('?')[0]} {args[1] if len(args) > 1 else ''}",
                file=sys.stderr,
            )

        # --- plumbing -----------------------------------------------------------------

        def _send(
            self,
            status: HTTPStatus,
            body: bytes,
            content_type: str,
            headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            for key, value in {**SECURITY_HEADERS, **(headers or {})}.items():
                self.send_header(key, value)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _html(
            self, status: HTTPStatus, text: str, headers: dict[str, str] | None = None
        ) -> None:
            self._send(status, text.encode("utf-8"), "text/html; charset=utf-8", headers)

        def _plain(self, status: HTTPStatus, text: str) -> None:
            self._send(status, text.encode("utf-8"), "text/plain; charset=utf-8")

        def _redirect(self, where: str, headers: dict[str, str] | None = None) -> None:
            self._send(
                HTTPStatus.SEE_OTHER, b"", "text/plain", {"Location": where, **(headers or {})}
            )

        def _sid(self) -> str | None:
            raw = self.headers.get("Cookie")
            if not raw:
                return None
            try:
                jar = SimpleCookie(raw)
            except CookieError:
                return None
            morsel = jar.get(COOKIE)
            return morsel.value if morsel else None

        _peek: dict[str, str] = {}  # noqa: RUF012 - set per request, by _form_ok

        def _form(self) -> dict[str, str] | None:
            return self._peek

        def _read_form(self) -> dict[str, str] | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return None
            if length < 0 or length > MAX_BODY:
                return None
            kind = self.headers.get("Content-Type", "").split(";")[0].strip()
            if kind != "application/x-www-form-urlencoded":
                return None
            raw = self.rfile.read(length).decode("utf-8", "replace")
            return {k: v[0] for k, v in parse_qs(raw, max_num_fields=10).items()}

        def _same_origin(self) -> bool:
            site = self.headers.get("Sec-Fetch-Site")
            if site is not None and site not in ("same-origin", "none"):
                return False
            origin = self.headers.get("Origin")
            if origin is None or origin == "null":
                return origin is None
            host = (self.headers.get("Host") or "").strip().lower()
            return origin.lower() in (f"http://{host}", f"https://{host}")

        def _guard(self) -> bool:
            if not app.host_ok(self.headers.get("Host")):
                self._plain(HTTPStatus.MISDIRECTED_REQUEST, "unknown host\n")
                return False
            return True

        # --- requests -----------------------------------------------------------------

        def do_HEAD(self) -> None:
            self.do_GET()

        def do_GET(self) -> None:
            if not self._guard():
                return
            path = self.path.split("?")[0]
            if path == "/board.css":
                self._asset("board.css", "text/css; charset=utf-8")
                return
            if path in ("/favicon.svg", "/favicon.ico"):
                self._asset("favicon.svg", "image/svg+xml")
                return
            if path == "/login":
                self._html(HTTPStatus.OK, login_page(error=None))
                return
            if path != "/":
                self._plain(HTTPStatus.NOT_FOUND, "not found\n")
                return
            session = app.session(self._sid())
            if session is None:
                self._redirect("/login")
                return
            flash, session.flash = session.flash, None
            now = app.clock()
            with app.brain() as brain:
                data = board(
                    brain,
                    zone=app.config.runtime.zone,
                    now=now,
                    quiet_days=app.config.jobs.quiet_days,
                )
            self._html(
                HTTPStatus.OK,
                board_page(
                    data,
                    zone=app.config.runtime.zone,
                    now=now,
                    csrf=session.csrf,
                    allow_moves=app.config.triage.allow_moves,
                    flash=flash,
                ),
            )

        def _asset(self, name: str, content_type: str) -> None:
            body = files("hugo.board").joinpath("static", name).read_bytes()
            self._send(HTTPStatus.OK, body, content_type)

        def do_POST(self) -> None:
            refused = self._refuse_post()
            if refused is not None:
                self._plain(*refused)
                return
            path = self.path.split("?")[0]
            form = self._form() or {}
            if path == "/login":
                self._login(form)
            elif path == "/logout":
                app.sign_out(self._sid())
                self._redirect("/login", {"Set-Cookie": _cookie("", max_age=0)})
            else:
                session = app.session(self._sid())
                assert session is not None  # _refuse_post checked it
                match = _ACTION.fullmatch(path)
                if path == "/outbox/seen":
                    session.flash = self._seen()
                elif match is not None:
                    session.flash = self._decide(int(match.group("id")), match.group("what"))
                else:
                    self._plain(HTTPStatus.NOT_FOUND, "not found\n")
                    return
                self._redirect("/")

        def _refuse_post(self) -> tuple[HTTPStatus, str] | None:
            """Why this POST is refused, or None. Only sign-in needs no session."""
            refusal: tuple[HTTPStatus, str] | None = None
            if not app.host_ok(self.headers.get("Host")):
                refusal = (HTTPStatus.MISDIRECTED_REQUEST, "unknown host\n")
            elif not self._same_origin():
                refusal = (HTTPStatus.FORBIDDEN, "cross-site request refused\n")
            elif not self._form_ok():
                refusal = (HTTPStatus.BAD_REQUEST, "bad form\n")
            elif self.path.split("?")[0] != "/login":
                session = app.session(self._sid())
                csrf = self._peek.get("csrf", "")
                if session is None:
                    refusal = (HTTPStatus.UNAUTHORIZED, "sign in first\n")
                elif not hmac.compare_digest(csrf.encode(), session.csrf.encode()):
                    refusal = (HTTPStatus.FORBIDDEN, "the form expired: reload the board\n")
            return refusal

        def _form_ok(self) -> bool:
            form = self._read_form()
            self._peek = form or {}
            return form is not None

        def _login(self, form: dict[str, str]) -> None:
            if app.locked():
                self._html(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    login_page(error="Too many wrong tokens. Wait a minute and try again."),
                )
                return
            sid = app.sign_in(form.get("token", ""))
            if sid is None:
                self._html(
                    HTTPStatus.UNAUTHORIZED, login_page(error="That is not the board token.")
                )
                return
            self._redirect("/", {"Set-Cookie": _cookie(sid, max_age=SESSION_SECONDS)})

        def _seen(self) -> tuple[str, str]:
            with app.brain() as brain:
                pending = [item.id for item in outbox(brain, pending_only=True)]
                if pending:
                    with brain.run(RUNTIME_SKILL, dry_run=True) as run:
                        mark_shown(brain, run, pending, now=app.clock())
            return ("good", "Notifications marked seen. Hugo stops reminding you about them.")

        def _decide(self, action_id: int, what: str) -> tuple[str, str]:
            with app.brain() as brain:
                return self._decide_in(brain, action_id, what)

        def _decide_in(self, brain: Brain, action_id: int, what: str) -> tuple[str, str]:
            config = app.config
            try:
                if what == "approve":
                    with brain.run(RUNTIME_SKILL, dry_run=not config.triage.allow_moves) as run:
                        approve(brain, run, [action_id], config=config, now=app.clock())
                    return ("good", f"Approved move {action_id}. The worker makes it shortly.")
                with brain.run(RUNTIME_SKILL, dry_run=True) as run:
                    reject(brain, run, [action_id], now=app.clock())
                return ("good", f"Rejected move {action_id}. Nothing will move.")
            except (MailPolicyError, BrainError) as exc:
                return ("bad", f"Move {action_id} was not changed: {exc}")

    return Handler


def _cookie(value: str, *, max_age: int) -> str:
    return f"{COOKIE}={value}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}"


class BoardServer(ThreadingHTTPServer):
    daemon_threads = True  # a stuck client never keeps the process from stopping


def serve(app: BoardApp) -> BoardServer:
    """The server, bound and ready; the caller runs `serve_forever`."""
    listen = check_board_address(app.config.board.listen, tailscale=app.config.board.tailscale)
    return BoardServer((listen, app.config.board.port), make_handler(app))
