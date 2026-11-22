"""The `gmail-login`, `gmail-status`, and `gmail-labels` commands, for one or more accounts.

Each account has a short label the captain picks, such as `personal` or `work`. Signing in to
one account writes only that account's token file. The commands print plain messages and never
a token, client secret, authorization code, or any message content. Each run writes its
outbound requests and its outcome to the JSON-lines step log.
"""

import secrets
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, TextIO

from back_office.config import GmailAppMode, GmailConfig
from back_office.gmail.client import GmailClient, Label, LabelType, connect, same_address
from back_office.gmail.errors import (
    LOGIN_COMMAND,
    GmailAuthError,
    LoginError,
    SignInRequiredError,
)
from back_office.gmail.http import GoogleHttp, Transport, https_transport
from back_office.gmail.oauth import AccessToken, LoopbackReceiver, Pkce, consent_url, exchange_code
from back_office.gmail.policy import GMAIL_READONLY_SCOPE
from back_office.gmail.storage import ClientInfo, SecretsStore, StoredToken, check_label
from back_office.logs import LogRecord, StepLogger, StepStatus, StepType, now_iso
from back_office.tasks import new_task_id

AGENT = "gmail-auth"

EXIT_OK = 0
EXIT_FAILED = 1

LOGIN_TIMEOUT_S = 300.0
"""How long gmail-login waits for the browser sign-in."""

TESTING_SIGN_IN_LIFETIME = timedelta(days=7)
"""Google: an External app in Testing status gets refresh tokens that expire in 7 days."""
WARN_BEFORE_EXPIRY = timedelta(days=2)

type Clock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Env:
    """Everything a command touches outside itself, replaceable in tests."""

    logger: StepLogger
    transport: Transport | None = None
    out: TextIO = field(default_factory=lambda: sys.stdout)
    err: TextIO = field(default_factory=lambda: sys.stderr)
    clock: Clock = _utc_now
    login_timeout_s: float = LOGIN_TIMEOUT_S


def login(config: GmailConfig, account: str, env: Env) -> int:
    """Sign in one account. Only that account's token file is ever written."""
    run = _Run("gmail-login", env, account)
    try:
        check_label(account)
        store = _store(config)
        store.check()
        client = store.load_client()
        previous = _recorded_email(store, account)
        others = _other_accounts(store, account)
        http = run.http()
        pkce = Pkce.new()
        state = secrets.token_urlsafe(32)
        with LoopbackReceiver() as receiver:
            url = consent_url(client.client_id, receiver.redirect_uri, state, pkce, previous)
            run.say(
                f"Signing in Gmail account '{account}' with read-only access "
                f"({GMAIL_READONLY_SCOPE})."
            )
            who = f"as {previous}" if previous else "with the Google account for this label"
            run.say(f"Open this URL in your browser and sign in {who}:")
            run.say("")
            run.say(f"  {url}")
            run.say("")
            run.say(f"Waiting up to {env.login_timeout_s:g} seconds for the sign-in ...")
            code = receiver.wait_for_code(state, env.login_timeout_s)
            grant = exchange_code(http, client, code, pkce, receiver.redirect_uri)
        # Verify which mailbox the token opens before anything is saved.
        gmail = GmailClient(http, AccessToken(grant.access_token, grant.scopes))
        email = gmail.profile().email
        if previous and not same_address(email, previous):
            raise LoginError(
                f"You signed in as {email}, but account '{account}' is {previous}. "
                f"Nothing was saved. Sign in as {previous}, or delete "
                f"{store.token_path(account)} first to use the label for another mailbox."
            )
        duplicate = next((label for label, e in others.items() if same_address(e, email)), None)
        if duplicate:
            raise LoginError(
                f"{email} is already signed in as account '{duplicate}'. Nothing was saved. "
                f"Use `{LOGIN_COMMAND} --account {duplicate}` to renew that sign-in."
            )
        token = StoredToken(account, email, grant.refresh_token, grant.scopes, env.clock())
        store.save_token(token)
        run.say(f"Signed in account '{account}' as {email}.")
        run.say(f"Sign-in saved to {store.token_path(account)} (owner-only, mode 0600).")
        for line in _lifetime_lines(config.app_mode, token, token.issued_at):
            run.say(line)
    except KeyboardInterrupt:
        run.fail("Sign-in cancelled. Nothing was saved.", "cancelled")
        return EXIT_FAILED
    except GmailAuthError as exc:
        if isinstance(exc, SignInRequiredError):
            exc.account = account
        run.fail(str(exc), type(exc).__name__)
        return EXIT_FAILED
    run.finish({"outcome": "signed_in"})
    return EXIT_OK


def status(config: GmailConfig, env: Env) -> int:
    """Report every account: its address, scope, and sign-in age."""
    run = _Run("gmail-status", env)
    try:
        store = _store(config)
        store.check()
        accounts = store.accounts()
    except GmailAuthError as exc:
        run.fail(str(exc), type(exc).__name__)
        return EXIT_FAILED
    if not accounts:
        run.say("Gmail: no accounts signed in.")
        run.fail(
            f"Run `{LOGIN_COMMAND} --account <label>` to sign in, for example "
            f"`{LOGIN_COMMAND} --account personal`.",
            "no_accounts",
            outcome="not_signed_in",
        )
        return EXIT_FAILED
    checker = _StatusChecker(config, store, run)
    results = {label: checker.report(label) for label in accounts}
    ok = all(outcome == "signed_in" for outcome in results.values())
    run.finish({"accounts": results}, StepStatus.OK if ok else StepStatus.FAILED)
    return EXIT_OK if ok else EXIT_FAILED


def labels(config: GmailConfig, account: str, env: Env) -> int:
    """List one account's labels: id, whether Gmail made it (system) or you did (user), name.

    It refreshes the token, checks the mailbox through the profile endpoint, and reads the
    label list. No label is created, changed, or deleted, and no message is read.
    """
    run = _Run("gmail-labels", env, account)
    try:
        check_label(account)
        store = _store(config)
        store.check()
        token = store.load_token(account)
        client = store.load_client()
        gmail, profile = connect(run.http(), client, token)
        found = sorted(gmail.labels(), key=_label_order)
    except GmailAuthError as exc:
        if isinstance(exc, SignInRequiredError):
            exc.account = account
        run.fail(str(exc), type(exc).__name__)
        return EXIT_FAILED
    run.say(f"Gmail labels for account '{account}' ({profile.email}):")
    run.say("")
    width = max([len("id"), *(len(label.id) for label in found)])
    run.say(f"  {'id':<{width}}  type    name")
    for label in found:
        run.say(f"  {label.id:<{width}}  {label.type.value:<6}  {_shown(label.name)}")
    counts = {kind.value: sum(label.type is kind for label in found) for kind in LabelType}
    run.say("")
    system, user = _plural(counts["system"], "system label"), _plural(counts["user"], "user label")
    run.say(f"{system}, made by Gmail, and {user}, made by you.")
    run.say("A folder in [[decision.cloud.sources]] is a label id from this list, not its name.")
    run.finish({"outcome": "listed", "labels": counts})
    return EXIT_OK


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _label_order(label: Label) -> tuple[bool, str, str]:
    """System labels first, then user labels, each by name."""
    return label.type is LabelType.USER, label.name.casefold(), label.id


def _shown(text: str) -> str:
    """`text` with each character that is not printable escaped, such as ESC as `\\x1b`, so a
    label name cannot move the cursor, recolour, or reorder the terminal's text."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in text)


class _StatusChecker:
    """Checks accounts one at a time. One account's failure never stops the others."""

    def __init__(self, config: GmailConfig, store: SecretsStore, run: _Run) -> None:
        self._config = config
        self._store = store
        self._run = run
        self._http = run.http()
        self._client: ClientInfo | None = None  # loaded once, on first need

    def report(self, label: str) -> str:
        """Print one account's block and return its outcome for the step log."""
        run = self._run
        run.account = label
        token: StoredToken | None = None
        try:
            token = self._store.load_token(label)
            self._client = self._client or self._store.load_client()
            gmail, profile = connect(self._http, self._client, token)
        except SignInRequiredError as exc:
            run.say(f"{label}: not signed in")
            if token is not None:
                self._age_lines(token)
            run.say(f"  {exc}")
            return type(exc).__name__
        except GmailAuthError as exc:
            run.say(f"{label}: error")
            run.say(f"  error: {exc}")
            return type(exc).__name__
        finally:
            run.account = None
        run.say(f"{label}: signed in as {profile.email}")
        run.say(f"  scope: {' '.join(sorted(gmail.scopes))}")
        run.say(f"  signed in at: {_when(token.issued_at, run.now())}")
        for line in _lifetime_lines(self._config.app_mode, token, run.now()):
            run.say(f"  {line}")
        return "signed_in"

    def _age_lines(self, token: StoredToken) -> None:
        now = self._run.now()
        self._run.say(f"  signed in at: {_when(token.issued_at, now)}, as {token.email}")
        testing = self._config.app_mode is GmailAppMode.TESTING
        if testing and now - token.issued_at >= TESTING_SIGN_IN_LIFETIME:
            self._run.say("  That is past the 7 day limit for apps in Testing status.")


def _recorded_email(store: SecretsStore, account: str) -> str | None:
    """The address this label was signed in as, if a readable token says so."""
    try:
        return store.load_token(account).email
    except SignInRequiredError:
        return None  # missing or corrupt: a fresh sign-in replaces it


def _other_accounts(store: SecretsStore, account: str) -> dict[str, str]:
    """label -> address for every other readable account. Read only, never written."""
    found = {}
    for label in store.accounts():
        if label == account:
            continue
        try:
            found[label] = store.load_token(label).email
        except GmailAuthError:
            continue  # an unreadable token cannot be compared; status reports it
    return found


def _store(config: GmailConfig) -> SecretsStore:
    return SecretsStore(config.secrets_dir)


def _lifetime_lines(mode: GmailAppMode, token: StoredToken, now: datetime) -> list[str]:
    if mode is not GmailAppMode.TESTING:
        return ["sign-in lifetime: no fixed expiry for this app mode"]
    expires = token.issued_at + TESTING_SIGN_IN_LIFETIME
    left = expires - now
    lines = [
        f"expires: about {_stamp(expires)} ({_relative(left)}), because the Google app is "
        "in Testing status, where sign-ins last 7 days"
    ]
    if left <= timedelta(0):
        lines.append("warning: this sign-in is past the 7 day limit and will stop working.")
    elif left <= WARN_BEFORE_EXPIRY:
        lines.append(f"warning: this sign-in expires {_relative(left)}.")
    if left <= WARN_BEFORE_EXPIRY:
        lines.append(f"Run `{LOGIN_COMMAND} --account {token.account}` to renew it.")
    return lines


def _when(moment: datetime, now: datetime) -> str:
    return f"{_stamp(moment)} ({_relative(moment - now)})"


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _relative(delta: timedelta) -> str:
    """'in 5 days', '2 hours ago', and so on."""
    seconds = abs(delta.total_seconds())
    if seconds >= 86_400:
        amount, unit = int(seconds // 86_400), "day"
    elif seconds >= 3_600:
        amount, unit = int(seconds // 3_600), "hour"
    else:
        return "in less than an hour" if delta >= timedelta(0) else "less than an hour ago"
    text = f"{amount} {unit}{'' if amount == 1 else 's'}"
    return f"in {text}" if delta >= timedelta(0) else f"{text} ago"


class _Run:
    """One command run: its output and its step-log records."""

    def __init__(self, command: str, env: Env, account: str | None = None) -> None:
        self._command = command
        self._env = env
        self._id = new_task_id()
        self._step = 0
        self.account = account  # the account the next requests belong to

    def now(self) -> datetime:
        return self._env.clock()

    def http(self) -> GoogleHttp:
        return GoogleHttp(self._env.transport or https_transport(), self._log_request)

    def say(self, line: str) -> None:
        print(line, file=self._env.out, flush=True)

    def fail(self, message: str, error: str, *, outcome: str = "error") -> None:
        print(f"error: {message}" if outcome == "error" else message, file=self._env.err)
        self.finish({"outcome": outcome, "error": error, "message": message}, StepStatus.FAILED)

    def finish(self, output: dict[str, Any], status: StepStatus = StepStatus.OK) -> None:
        command: dict[str, Any] = {"command": self._command}
        if self._command in {"gmail-login", "gmail-labels"}:
            command["account"] = self.account
        self._write(StepType.TERMINAL, command, output, 0.0, status)

    def _log_request(
        self, input_: dict[str, Any], output: dict[str, Any], ms: float, status: StepStatus
    ) -> None:
        self._write(StepType.HTTP_REQUEST, {**input_, "account": self.account}, output, ms, status)

    def _write(
        self,
        step_type: StepType,
        input_: dict[str, Any],
        output: dict[str, Any],
        ms: float,
        status: StepStatus,
    ) -> None:
        self._step += 1
        self._env.logger.write(
            LogRecord(
                request_id=f"{self._id}-{self._step}",
                task_id=self._id,
                timestamp=now_iso(),
                agent=AGENT,
                model="none",
                step=self._step,
                step_type=step_type,
                input=input_,
                output=output,
                duration_ms=ms,
                status=status,
            )
        )
