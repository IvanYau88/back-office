"""The private board's web server: standard library only, on this machine only.

- It listens on 127.0.0.1, or on this machine's Tailscale address when the owner turned that
  on (`config.check_board_address`), never on a wildcard or a LAN address.
- Every page but the sign-in page needs a session, which only the board token from `.env`
  opens (compared in constant time). Sessions live in memory, so a restart signs out.
- The `Host` header must name the address the board listens on, so a web page elsewhere
  cannot reach it through a DNS trick. A POST must carry its session's CSRF token, and come
  from the board's own origin when the browser says where it came from.
- Approve and Reject call `runtime/actions.py`, the same code as `hugo actions`, with all of
  6c's checks, and a label the owner picks is a correction through `learn/corrections.py`, as
  `hugo correct` makes. Later only reorders this session's deck. Nothing here moves mail,
  calls the model, or talks to Discord.
- Responses allow only this server's own stylesheet and script (no inline script or style),
  and forbid frames, other origins, caching, and referrers.
"""

import hmac
import json
import re
import secrets
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode

from hugo.act.policy import asks_after, goes_on, wants_doing
from hugo.act.store import (
    ACT_SKILL,
    OPEN,
    Task,
    TaskOpenError,
    add_task,
    answer_task,
    get_task,
    stop_task,
    tasks,
)
from hugo.act.view import View
from hugo.board.doing import Doing, task_line, task_state
from hugo.board.home import home_page
from hugo.board.jobs import jobs_page
from hugo.board.mailday import day_links, mail_day, mail_day_page, parse_day
from hugo.board.notes import notes_page
from hugo.board.page import (
    FIXED_QUESTIONS,
    LABEL_NAMES,
    AskView,
    Context,
    ask_page,
    decisions_page,
    email_page,
    login_page,
    money_page,
    settings_page,
)
from hugo.board.point import point_page
from hugo.board.task import task_page
from hugo.board.views import Hub, hub, mail_row
from hugo.board.voice import (
    HUSH,
    MAX_RECORDING,
    ask_by_voice,
    call_status,
    recording_type,
    reply_text,
    speak,
)
from hugo.brain.db import BrainError
from hugo.brain.store import Brain
from hugo.brief.store import load as load_brief
from hugo.careerops.desk import CAREER_SKILL, ask_careerops
from hugo.careerops.words import for_careerops
from hugo.config import AppConfig, check_board_address
from hugo.jobsearch.commands import JOBS_SKILL
from hugo.jobsearch.store import (
    JobsError,
    owner_edit,
    undo_report,
    undo_stage,
)
from hugo.learn.corrections import CorrectionError, correct, review_items
from hugo.mail.policy import MailPolicyError
from hugo.mail.received import load_day
from hugo.money import holdings
from hugo.money.holdings import MONEY_SKILL
from hugo.notes.markdown import write_notes
from hugo.notes.store import (
    NOTE_SKILL,
    NotesError,
    edit,
    keep,
    note_mail,
    notes,
    owner_line,
    remove,
)
from hugo.point.store import POINT_SKILL, PointError, add_point, points
from hugo.runtime.actions import action, approve, reject
from hugo.runtime.store import RUNTIME_SKILL, mark_shown, outbox
from hugo.runtime.wake import wake, wake_path
from hugo.screens.jobmove import job_move, may_be_move
from hugo.screens.store import (
    ASK_SKILL,
    Answer,
    add_question,
    conversations,
    current_conversation,
    last_task,
    new_conversation,
    question,
    thread,
)
from hugo.screens.tools import STAGE_TITLES
from hugo.secret import Secret
from hugo.voice.client import VoiceClient
from hugo.voice.files import DEFAULT_VOICE, VOICES, installed_voices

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
        "script-src 'self'",
        "img-src 'self'",
        "font-src 'self'",
        "connect-src 'self'",
        "media-src 'self'",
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
_STOP = re.compile(r"\W*(?:please )?(?:stop|cancel|no)(?: it| that| please)*\W*", re.IGNORECASE)
_CARD = re.compile(r"[ame][1-9]\d{0,9}")
_DECISION = re.compile(r"/decisions/(?P<kind>[ame])(?P<id>[1-9]\d{0,9})")
_JOB = re.compile(r"/jobs/(?P<id>[1-9]\d{0,9})(?P<undo>/undo)?")
_NOTE = re.compile(r"/notes/(?P<id>[1-9]\d{0,9})")
_EMAIL = re.compile(r"/email/(?P<id>[1-9]\d{0,9})")
PAGES = (
    "/",
    "/decisions",
    "/ask",
    "/email",
    "/jobs",
    "/money",
    "/notes",
    "/point",
    "/do",
    "/settings",
)
MONEY_FORMS = ("/money/account", "/money/buy", "/money/sell", "/money/cash")
LIVE = "/do/live"  # GET ?task=N: how far a task is, and which picture is its newest
PICTURE = "/do/picture"  # GET ?task=N: that picture, from memory
VOICE = "/ask/voice"  # POST one utterance; GET .../status, .../reply, .../hush
SAMPLE = "/settings/voice/sample"  # GET ?v=<a listed voice's key>: its sample, by fixed name
PICK_VOICE = "/settings/voice"  # POST the voice to speak in on a call
CSRF_HEADER = "X-Hugo-CSRF"
# The vendored Geist faces, the only weights board.css uses (static/fonts/README.md).
FONTS = (
    "Geist-Regular.woff2",
    "Geist-Medium.woff2",
    "GeistMono-Regular.woff2",
    "GeistMono-Medium.woff2",
)
ASSETS = {
    "/board.css": ("board.css", "text/css; charset=utf-8"),
    "/board.js": ("board.js", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/favicon.ico": ("favicon.svg", "image/svg+xml"),
    **{f"/fonts/{name}": (f"fonts/{name}", "font/woff2") for name in FONTS},
}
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
    moved: int | None = None  # the application just moved, for the Jobs page's Undo
    later: list[str] = field(default_factory=list)  # deck cards put off, oldest first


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
    careerops: bool = False  # whether the owner's CareerOps chat is connected
    lock: threading.Lock = field(default_factory=threading.Lock)

    def view(self) -> View:
        return View(self.db_path)

    def voice(self) -> VoiceClient:
        """The voice service on 127.0.0.1, which the board's token opens."""
        return VoiceClient(self.config.voice.port, self.token)

    @contextmanager
    def brain(self) -> Iterator[Brain]:
        brain = Brain.open(self.db_path, after_run=self.after_run)
        try:
            yield brain
        finally:
            brain.close()

    def wake_worker(self) -> None:
        """Nudge the worker after a question is committed, so it starts on it at once; with
        no worker listening, its regular look finds the question."""
        wake(wake_path(self.db_path))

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
        if not self.config.board.tailscale:
            return False
        # This machine's Tailscale name: on the board's port when it listens on its Tailscale
        # address, or with no port when `tailscale serve` forwards HTTPS to 127.0.0.1.
        name, colon, port = host.rpartition(":")
        if not colon:
            name, port = host, ""
        return _TS_NAME.fullmatch(name) is not None and port in (str(self.config.board.port), "")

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

        def _json(self, status: HTTPStatus, value: dict[str, Any]) -> None:
            self._send(status, json.dumps(value).encode(), "application/json")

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
            path, _, query = self.path.partition("?")
            if path in ASSETS:
                self._asset(*ASSETS[path])
                return
            if path == "/login":
                self._html(HTTPStatus.OK, login_page(error=None))
                return
            if path.startswith(f"{VOICE}/") or path in {SAMPLE, LIVE, PICTURE}:
                self._voice_get(path, query)
                return
            if path not in PAGES:
                self._plain(HTTPStatus.NOT_FOUND, "not found\n")
                return
            session = app.session(self._sid())
            if session is None:
                self._redirect("/login")
                return
            flash, session.flash = session.flash, None
            args = {k: v[0] for k, v in parse_qs(query, max_num_fields=5).items()}
            self._html(HTTPStatus.OK, self._page(path, args, session, flash))

        def _page(
            self, path: str, args: dict[str, str], session: Session, flash: tuple[str, str] | None
        ) -> str:
            config = app.config
            now = app.clock()
            ctx = Context(
                zone=config.runtime.zone,
                now=now,
                csrf=session.csrf,
                allow_moves=config.triage.allow_moves,
                model=config.model.name,
                flash=flash,
            )
            with app.brain() as brain:
                data: Hub = hub(
                    brain,
                    zone=ctx.zone,
                    now=now,
                    quiet_days=config.jobs.quiet_days,
                    later=list(session.later),
                    money_settings=config.money,
                )
                profile = brain.owner()
                owner = profile.display_name if path == "/settings" else None
                view = (
                    replace(_ask_view(brain, args, app.view()), owner=profile.display_name)
                    if path == "/ask"
                    else AskView()
                )
                today = now.astimezone(ctx.zone).date()
                brief = load_brief(brain, today) if path == "/" else None
                picked = _number(args.get("m")) if path == "/email" else None
                opened = mail_row(brain, picked) if picked is not None else None
                shown_day = parse_day(args.get("day")) if path == "/email" else None
                one_day = None
                if shown_day is not None:
                    received = load_day(config.paths.data_dir, shown_day)
                    one_day = mail_day(brain, shown_day, ctx.zone, received)
                if path == "/point":
                    return point_page(data, ctx, points(brain))
                if path == "/do":
                    return task_page(data, ctx, tasks(brain))
                if path == "/notes":
                    return notes_page(
                        data,
                        ctx,
                        notes(brain),
                        picked=_number(args.get("n")),
                        mail=note_mail(brain),
                    )
            if path == "/jobs":
                moved, session.moved = session.moved, None
            if path == "/decisions":
                return decisions_page(
                    data,
                    ctx,
                    selected=args.get("d"),
                    following=args.get("next"),
                    mailbox=mailbox(config),
                )
            if path == "/ask":
                question = args.get("q")
                return ask_page(
                    data,
                    ctx,
                    question=question if question in FIXED_QUESTIONS else None,
                    view=view,
                )
            pages: dict[str, Callable[[], str]] = {
                "/email": lambda: (
                    email_page(data, ctx, opened=opened, days=day_links(ctx))
                    if one_day is None
                    else mail_day_page(data, ctx, one_day)
                ),
                "/jobs": lambda: jobs_page(data, ctx, moved=moved),
                "/money": lambda: money_page(data, ctx, account=args.get("account")),
                "/settings": lambda: settings_page(
                    data,
                    ctx,
                    owner=owner,
                    mailbox=mailbox(config),
                    voices=[
                        (v, v.sample(config.paths.data_dir).is_file())
                        for v in installed_voices(config.paths.data_dir)
                    ],
                    voice=profile.voice or DEFAULT_VOICE,
                ),
            }
            return pages.get(path, lambda: home_page(data, ctx, brief))()

        def _asset(self, name: str, content_type: str) -> None:
            body = files("hugo.board").joinpath("static", name).read_bytes()
            self._send(HTTPStatus.OK, body, content_type)

        def do_POST(self) -> None:
            if self.path.split("?")[0] == VOICE:
                self._voice_post()
                return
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
                match = _DECISION.fullmatch(path)
                if path == "/outbox/seen":
                    session.flash = self._seen()
                    self._redirect("/")
                elif path in {"/ask", "/ask/new"}:
                    self._ask_post(session, path, form)
                elif path == PICK_VOICE:
                    session.flash = self._pick_voice(form.get("voice", ""))
                    self._redirect("/settings")
                elif path in MONEY_FORMS:
                    session.flash = self._money(path, form)
                    view = form.get("view", "")
                    # Back to the account the form was sent from: "all" or an id, never text.
                    shown = view if view == "all" or (view.isascii() and view.isdigit()) else ""
                    self._redirect(f"/money?account={shown}" if shown else "/money")
                elif match is not None:
                    key = match.group("kind") + match.group("id")
                    session.flash = self._decide(session, key, form)
                    # Back to the same card, so a refusal stays in view. A card that is gone or
                    # put off gives way to the one after it, or to the first.
                    after = form.get("next", "")
                    asked = {} if form.get("do") == "later" else {"d": key}
                    if _CARD.fullmatch(after):
                        asked["next"] = after
                    self._redirect(f"/decisions?{urlencode(asked)}" if asked else "/decisions")
                elif not self._record_post(session, path, form):
                    self._plain(HTTPStatus.NOT_FOUND, "not found\n")

        def _record_post(self, session: Session, path: str, form: dict[str, str]) -> bool:
            """A form on one email, one application, the notes, or Show me where. False when
            the path is none of them."""
            email, note = _EMAIL.fullmatch(path), _NOTE.fullmatch(path)
            job = _JOB.fullmatch(path)
            if email is not None:
                # "Not right" on a sorted email: the owner's label, as a correction.
                # Nothing moves; it is the same path as a label decision.
                message_id = int(email.group("id"))
                with app.brain() as brain:
                    session.flash = self._label(brain, message_id, form.get("choice", ""))
                self._redirect(f"/email?m={message_id}")
            elif job is not None:
                self._move_job(session, int(job.group("id")), form, undo=bool(job.group("undo")))
                self._redirect("/jobs")
            elif note is not None or path == "/notes/add":
                shown, session.flash = self._note(note, form)
                self._redirect(f"/notes?n={shown}" if shown else "/notes")
            elif path == "/point":
                try:
                    with app.brain() as brain, brain.run(POINT_SKILL, dry_run=False) as run:
                        add_point(brain, run, form.get("goal", ""), now=app.clock())
                    app.wake_worker()
                except PointError as exc:
                    session.flash = ("bad", str(exc).capitalize() + ".")
                self._redirect("/point")
            elif path in {"/do", "/do/stop", "/do/answer"}:
                session.flash = self._task_post(path, form)
                asked = _number(form.get("q"))  # the chat's question, when it was sent there
                self._redirect(f"/ask?id={asked}" if asked else "/do")
            else:
                return False
            return True

        def _move_job(
            self, session: Session, app_id: int, form: dict[str, str], *, undo: bool
        ) -> None:
            """The owner moves an application to another stage, or takes the last move back."""
            session.moved = None
            try:
                with app.brain() as brain, brain.run(JOBS_SKILL, dry_run=False) as run:
                    if undo:
                        report = _number(form.get("report"))  # the CareerOps answer to undo
                        moved = (
                            undo_report(brain, run, app_id, question=report)
                            if report
                            else undo_stage(brain, run, app_id)
                        )
                        said = f"{moved.company} is back in {STAGE_TITLES[moved.stage]}."
                    else:
                        moved = owner_edit(brain, run, app_id, stage=form.get("stage", ""))
                        said = f"Moved {moved.company} to {STAGE_TITLES[moved.stage]}."
                        session.moved = moved.id
            except JobsError as exc:
                session.flash = ("bad", f"Not moved: {exc}.")
            else:
                session.flash = ("good", said)

        def _task_post(self, path: str, form: dict[str, str]) -> tuple[str, str] | None:
            """Ask for a task, stop it, or answer the step that waits. Hugo's worker acts."""
            now, task = app.clock(), _number(form.get("task")) or 0
            try:
                with app.brain() as brain, brain.run(ACT_SKILL, dry_run=False) as run:
                    if path == "/do":
                        add_task(brain, run, form.get("goal", ""), now=now)
                    elif path == "/do/stop":
                        stop_task(brain, run, task, now=now)
                    elif form.get("say") in {"yes", "no"}:
                        step = _number(form.get("step"))
                        if step is not None:
                            answer_task(brain, run, task, step, yes=form["say"] == "yes")
            except (PointError, TaskOpenError) as exc:
                return ("bad", str(exc).capitalize() + ".")
            app.wake_worker()
            return None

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

        def _ask_post(self, session: Session, path: str, form: dict[str, str]) -> None:
            """A question in the conversation on screen, or a fresh conversation."""
            if path == "/ask/new":
                with app.brain() as brain, brain.run(ASK_SKILL, dry_run=False) as run:
                    new_conversation(brain, run, now=app.clock())
                self._redirect("/ask")
                return
            asked, flash = self._ask(form)
            if flash is not None:
                session.flash = flash
            self._redirect(f"/ask?id={asked}" if asked else "/ask")

        def _ask(self, form: dict[str, str]) -> tuple[int | None, tuple[str, str] | None]:
            """Store a free question and its event; the worker answers it, never the board.
            What is for CareerOps (`for_careerops`, or a reply on its card) goes to it: typed
            words only, as a call never comes here. What the owner typed as a task for their PC
            (`wants_doing`) starts as one, as does what goes on with the task just before it
            (`goes_on`) or asks how it went (`asks_after`), and a typed "stop" stops the one
            under way."""
            text = form.get("text", "")
            try:
                if _STOP.fullmatch(text) and (open_task := self._open_task()) is not None:
                    self._task_post("/do/stop", {"task": str(open_task.id)})
                    return None, None
                now, chat = app.clock(), _number(form.get("conversation"))
                moved = self._job_said(text, form) if form.get("to") != "careerops" else None
                if moved is not None:
                    return moved, None
                if app.careerops and (form.get("to") == "careerops" or for_careerops(text)):
                    with app.brain() as brain, brain.run(CAREER_SKILL, dry_run=False) as run:
                        asked = ask_careerops(brain, run, text, now=now, conversation=chat)
                    app.wake_worker()
                    return asked, None
                with app.brain() as brain:
                    after = last_task(brain, chat, now=now)
                    last = None if after is None else get_task(brain, after)
                if last is None or not (goes_on(text) or asks_after(text, last.goal)):
                    after = None
                if after is not None or wants_doing(text):
                    with (
                        app.brain() as brain,
                        brain.run(ACT_SKILL, dry_run=False) as run,
                        brain.transaction(),  # the task and its place in the chat, or none
                    ):
                        task = add_task(brain, run, text, now=now, after=after)
                        asked = add_question(
                            brain, run, text, now=now, conversation=chat, task=task
                        )
                    app.wake_worker()
                    return asked, None
                with app.brain() as brain, brain.run(ASK_SKILL, dry_run=False) as run:
                    asked = add_question(brain, run, text, now=now, conversation=chat)
            except ValueError as exc:
                return None, ("bad", str(exc).capitalize() + ".")
            app.wake_worker()
            return asked, None

        def _job_said(self, text: str, form: dict[str, str]) -> int | None:
            """Move an application the owner typed about, and store what was said, or None when
            it is about something else. Typed words only: a call stores its question elsewhere."""
            pick, chat = _number(form.get("pick")), _number(form.get("conversation"))
            with app.brain() as brain:
                before = thread(brain, chat or current_conversation(brain) or 0)
                answer = before[-1].answer if before else None
                last = answer.job if answer else None
                if not may_be_move(text, last, pick):
                    return None
                with brain.run(JOBS_SKILL, dry_run=False) as run, brain.transaction():
                    said = job_move(brain, run, text, last=last, pick=pick)
                    if said is None:
                        return None
                    done = Answer("stack", [], job=said.job or {"kind": "said"})
                    now = app.clock()
                    return add_question(
                        brain, run, text, now=now, conversation=chat, done=done, said=said.text
                    )

        def _open_task(self) -> Task | None:
            with app.brain() as brain:
                return next((t for t in tasks(brain, limit=1) if t.status in OPEN), None)

        def _live(self, path: str, query: str) -> None:
            """What the chat's view of a task looks at: its state, or its newest picture."""
            if app.session(self._sid()) is None:
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "Sign in again."})
                return
            asked = _number(parse_qs(query, max_num_fields=2).get("task", [""])[0]) or 0
            if path == PICTURE:
                body = app.view().picture(asked)
                if body is None:
                    self._plain(HTTPStatus.NOT_FOUND, "no picture\n")
                else:
                    self._send(HTTPStatus.OK, body, "image/jpeg")
                return
            with app.brain() as brain:
                task = get_task(brain, asked)
            if task is None:
                self._json(HTTPStatus.NOT_FOUND, {"error": "No such task."})
                return
            state = {"state": task_state(task), "doing": task_line(task)}
            self._json(HTTPStatus.OK, {**state, **app.view().live(task.id)})

        def _sample(self, query: str) -> None:
            """A voice's sample, for Settings: only a listed voice's file, by its fixed name."""
            if app.session(self._sid()) is None:
                self._plain(HTTPStatus.UNAUTHORIZED, "sign in first\n")
                return
            key = parse_qs(query, max_num_fields=1).get("v", [""])[0]
            voice = VOICES.get(key)
            path = voice.sample(app.config.paths.data_dir) if voice else None
            if path is None or not path.is_file():
                self._plain(HTTPStatus.NOT_FOUND, "no such sample\n")
                return
            self._send(HTTPStatus.OK, path.read_bytes(), "audio/wav")

        def _note(
            self, line: re.Match[str] | None, form: dict[str, str]
        ) -> tuple[int | None, tuple[str, str]]:
            """The owner's own line, or their word on one of Hugo's. The note to show, and what
            to say."""
            now, do = app.clock(), form.get("do", "")
            try:
                with app.brain() as brain, brain.run(NOTE_SKILL, dry_run=False) as run:
                    shown: int | None
                    if line is None:
                        shown = owner_line(
                            brain,
                            run,
                            title=form.get("title", ""),
                            kind=form.get("kind", ""),
                            text=form.get("text", ""),
                            now=now,
                        )
                        said = "Saved."
                    elif do == "keep":
                        shown = keep(brain, run, int(line.group("id")), now=now)
                        said = "Kept. Hugo can use it now."
                    elif do == "edit":
                        shown = edit(brain, run, int(line.group("id")), form.get("text", ""))
                        said = "Saved."
                    elif do == "delete":
                        shown = remove(brain, run, int(line.group("id")))
                        said = "Gone. Hugo will not propose it again."
                    else:
                        raise NotesError("choose what to do with the line")
                    write_notes(notes(brain), app.config.paths.data_dir / "notes")
            except NotesError as exc:
                return None, ("bad", f"Not saved: {exc}.")
            return shown, ("good", said)

        def _pick_voice(self, key: str) -> tuple[str, str]:
            installed = {v.key: v for v in installed_voices(app.config.paths.data_dir)}
            if key not in installed:
                return ("bad", "Not saved: pick one of the installed voices.")
            with app.brain() as brain, brain.run(RUNTIME_SKILL, dry_run=True) as run:
                brain.set_voice(run, key)
            return ("good", f"Saved. I speak as {installed[key].name} on your next call.")

        # --- a call: voice only asks -----------------------------------------------------

        def _voice_post(self) -> None:
            """One utterance from board.js: the raw recording, with the CSRF token in a
            header. Held in memory for this request only, and never logged."""
            session = app.session(self._sid())
            csrf = self.headers.get(CSRF_HEADER, "")
            kind = recording_type(self.headers.get("Content-Type"))
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                length = -1
            if not app.host_ok(self.headers.get("Host")):
                self._plain(HTTPStatus.MISDIRECTED_REQUEST, "unknown host\n")
            elif not self._same_origin():
                self._plain(HTTPStatus.FORBIDDEN, "cross-site request refused\n")
            elif session is None:
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "Sign in again."})
            elif not hmac.compare_digest(csrf.encode(), session.csrf.encode()):
                self._json(HTTPStatus.FORBIDDEN, {"error": "The page expired: reload it."})
            elif kind is None:
                self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Not a recording."})
            elif not 0 < length <= MAX_RECORDING:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Too long."})
            else:
                audio = self.rfile.read(length)
                with app.brain() as brain:
                    status, value = ask_by_voice(
                        brain,
                        app.voice(),
                        audio,
                        kind,
                        now=app.clock(),
                        conversation=_number(
                            parse_qs(self.path.partition("?")[2], max_num_fields=1).get("c", [""])[
                                0
                            ]
                        ),
                    )
                del audio
                if "id" in value:
                    app.wake_worker()
                self._json(status, value)

        def _voice_get(self, path: str, query: str) -> None:
            if path in {LIVE, PICTURE}:
                self._live(path, query)
                return
            if path == SAMPLE:
                self._sample(query)
                return
            if app.session(self._sid()) is None:
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "Sign in again."})
                return
            args = {k: v[0] for k, v in parse_qs(query, max_num_fields=2).items()}
            raw = args.get("id", "")
            question_id = int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 10 else None
            if path == f"{VOICE}/hush":
                self._send(HTTPStatus.OK, HUSH, "audio/wav")
            elif path == f"{VOICE}/status" and question_id is not None:
                with app.brain() as brain:
                    self._json(HTTPStatus.OK, call_status(brain, question_id))
            elif path == f"{VOICE}/reply":
                with app.brain() as brain:
                    text = reply_text(brain, question_id=question_id, say=args.get("say"))
                    voice = brain.owner().voice or DEFAULT_VOICE
                if text is None:
                    self._plain(HTTPStatus.NOT_FOUND, "nothing to say\n")
                else:
                    said = speak(app.voice(), text, voice if voice in VOICES else DEFAULT_VOICE)
                    self._send(said.status, said.body, said.content_type)
            else:
                self._plain(HTTPStatus.NOT_FOUND, "not found\n")

        def _seen(self) -> tuple[str, str]:
            with app.brain() as brain:
                pending = [item.id for item in outbox(brain, pending_only=True)]
                if pending:
                    with brain.run(RUNTIME_SKILL, dry_run=True) as run:
                        mark_shown(brain, run, pending, now=app.clock())
            return ("good", "Notifications marked seen. Hugo stops reminding you about them.")

        def _money(self, path: str, form: dict[str, str]) -> tuple[str, str]:
            """One of the owner's own entries, checked by `holdings` as the CLI's are."""
            today = app.clock().astimezone(app.config.runtime.zone).date()
            try:
                with app.brain() as brain, brain.run(MONEY_SKILL, dry_run=False) as run:
                    if path == "/money/account":
                        account = holdings.add_account(
                            brain, run, form.get("name", ""), form.get("kind", "")
                        )
                        return ("good", f"Added the account {account.name}.")
                    account = holdings.account_named(brain, form.get("account", ""))
                    if path == "/money/buy":
                        holdings.buy(
                            brain,
                            run,
                            account,
                            ticker=form.get("ticker", ""),
                            shares=form.get("shares", ""),
                            cost_per_share=form.get("cost", ""),
                            bought_on=form.get("date", ""),
                            today=today,
                        )
                        return ("good", f"Recorded the lot in {account.name}.")
                    if path == "/money/sell":
                        holdings.sell(
                            brain,
                            run,
                            account,
                            ticker=form.get("ticker", ""),
                            shares=form.get("shares", ""),
                            price=form.get("price", ""),
                            sold_on=form.get("date", ""),
                            today=today,
                        )
                        return ("good", f"Recorded the sale in {account.name}.")
                    holdings.set_cash(
                        brain,
                        run,
                        account,
                        amount=form.get("amount", ""),
                        as_of=form.get("date", ""),
                        today=today,
                    )
                    return ("good", f"Set the cash balance of {account.name}.")
            except holdings.HoldingsError as exc:
                return ("bad", f"Not saved: {exc}.")

        def _decide(self, session: Session, key: str, form: dict[str, str]) -> tuple[str, str]:
            what, choice = form.get("do", ""), form.get("choice", "")
            if what == "later":
                with app.lock:
                    if key in session.later:
                        session.later.remove(key)
                    session.later.append(key)
                return ("good", "Put off for now. It waits at the back of the deck.")
            with app.brain() as brain:
                if key.startswith("a"):
                    return self._decide_move(brain, int(key[1:]), what, choice)
                if key.startswith("m") and what == "approve":
                    return self._label(brain, int(key[1:]), choice)
            return ("bad", "That decision has nothing to approve or reject.")

        def _decide_move(
            self, brain: Brain, action_id: int, what: str, choice: str
        ) -> tuple[str, str]:
            """Approve makes Hugo's move (refused while live moves are off), Leave and Reject
            turn it down, and another label is a correction that also turns the move down."""
            config = app.config
            try:
                if what == "approve" and choice == "move":
                    with brain.run(RUNTIME_SKILL, dry_run=not config.triage.allow_moves) as run:
                        approve(brain, run, [action_id], config=config, now=app.clock())
                    return ("good", f"Approved move {action_id}. The worker makes it shortly.")
                if what == "approve" and choice.startswith("label:"):
                    saved = self._label(brain, self._message_of(brain, action_id), choice)
                    if saved[0] == "bad":
                        return saved
                elif not (what == "reject" or (what == "approve" and choice == "leave")):
                    return ("bad", f"Move {action_id} was not changed: pick a choice first.")
                with brain.run(RUNTIME_SKILL, dry_run=True) as run:
                    reject(brain, run, [action_id], now=app.clock())
            except (MailPolicyError, BrainError) as exc:
                return ("bad", f"Move {action_id} was not changed: {exc}")
            if what == "approve" and choice.startswith("label:"):
                return ("good", f"Saved your label and turned down move {action_id}.")
            return ("good", f"Rejected move {action_id}. Nothing will move.")

        def _message_of(self, brain: Brain, action_id: int) -> int:
            item = action(brain, action_id)
            row = brain.conn.execute(
                "SELECT id FROM messages WHERE folder = ? AND uidvalidity = ? AND uid = ?",
                (item.folder, item.uidvalidity, item.uid),
            ).fetchone()
            if row is None:
                raise BrainError("the email is no longer in the ledger")
            return int(row[0])

        def _label(self, brain: Brain, message_id: int, choice: str) -> tuple[str, str]:
            """The owner's label for one email, recorded as a correction, as `hugo correct`
            records it. Nothing moves."""
            label = choice.removeprefix("label:")
            if not choice.startswith("label:") or label not in LABEL_NAMES:
                return ("bad", "Pick a label first.")
            mail = mail_row(brain, message_id)
            if mail is None:
                return ("bad", "That email is no longer in the ledger.")
            try:
                items = [i for i in review_items(brain, mail.run_id) if i.item_ref == mail.ref]
                if not items:
                    raise CorrectionError("the email is not in its triage run's log")
                with brain.run("corrections", dry_run=True) as run:
                    correct(brain, run, items[0], triage_run_id=mail.run_id, label=label)
            except (CorrectionError, BrainError, ValueError) as exc:
                return ("bad", f"Your label was not saved: {exc}")
            return ("good", f"Saved: {LABEL_NAMES[label].lower()}. Hugo learns from it.")

    return Handler


def _number(raw: str | None) -> int | None:
    """An id from a query or a form: digits only, or None."""
    if raw is None or not raw.isascii() or not raw.isdigit() or len(raw) > 10:
        return None
    return int(raw)


def _ask_view(brain: Brain, args: dict[str, str], view: View) -> AskView:
    """The conversation `?id=` (a question in it) or `?c=` names, else the current one; with
    `?all=1`, as the whole thread (History)."""
    asked = _number(args.get("id"))
    found = question(brain, asked) if asked is not None else None
    chosen = found.conversation_id if found is not None else _number(args.get("c"))
    if chosen is None or not thread(brain, chosen):
        chosen = current_conversation(brain)
    asks = thread(brain, chosen) if chosen is not None else []
    linked = [q.answer.task for q in asks if q.answer is not None and q.answer.task]
    done = [t for n in linked if (t := get_task(brain, n)) is not None]
    return AskView(
        conversation=chosen,
        thread=asks,
        tasks={t.id: Doing(t, view.has(t.id)) for t in done},
        history=conversations(brain),
        full=args.get("all") == "1",
    )


def mailbox(config: AppConfig) -> str:
    """The kind of mailbox, from the mail server's name."""
    host = config.mail.host.lower()
    for word, name in (("yahoo", "Yahoo"), ("gmail", "Gmail"), ("outlook", "Outlook")):
        if word in host:
            return name
    return config.mail.host


def _cookie(value: str, *, max_age: int) -> str:
    return f"{COOKIE}={value}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}"


class BoardServer(ThreadingHTTPServer):
    daemon_threads = True  # a stuck client never keeps the process from stopping


def serve(app: BoardApp) -> BoardServer:
    """The server, bound and ready; the caller runs `serve_forever`."""
    listen = check_board_address(app.config.board.listen, tailscale=app.config.board.tailscale)
    return BoardServer((listen, app.config.board.port), make_handler(app))
