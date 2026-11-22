"""No token, refresh token, client secret, authorization code, or PKCE verifier ever shows up
in printed output, the JSON-lines step log, Python logging, or exception text.

Each scenario runs a real command with the JSONL logger, and the fake Google is adversarial:
its error descriptions echo the secrets back, so any code that prints them would be caught.
"""

import http.client
import io
import logging
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest

from back_office.config import GmailConfig
from back_office.gmail import commands
from back_office.gmail.commands import Env
from back_office.gmail.errors import GmailAuthError
from back_office.gmail.http import GoogleHttp, https_transport
from back_office.gmail.oauth import Pkce, exchange_code, refresh_access_token
from back_office.gmail.secret import Secret
from back_office.gmail.storage import ClientInfo
from back_office.logs import JsonlLogger
from tests.fakes import make_gmail_config
from tests.gmail_fakes import (
    ACCESS_TOKEN,
    ACCOUNT,
    AUTH_CODE,
    CLIENT_ID,
    CLIENT_SECRET,
    NOW,
    REFRESH_TOKEN,
    SECRETS,
    WORK_EMAIL,
    WORK_REFRESH_TOKEN,
    BrowserTerminal,
    FakeGoogle,
    profile_ok,
    token_ok,
    token_path,
    two_accounts,
    write_client,
    write_token,
)

ECHO = " ".join(SECRETS)  # an error body that repeats every secret
ECHO_ERROR = (400, {"error": "invalid_grant", "error_description": ECHO, "token": ECHO})
ECHO_API_ERROR = (
    403,
    {"error": {"code": 403, "message": ECHO, "status": ECHO, "errors": [{"reason": ECHO}]}},
)
WIDE_SCOPE = (200, {**token_ok()[1], "scope": "https://mail.google.com/"})


class Scenario:
    def __init__(self, gmail: GmailConfig) -> None:
        self.gmail = gmail
        self.google = FakeGoogle()
        self.out: io.StringIO = io.StringIO()
        self.err = io.StringIO()

    def env(self, log_path: Path) -> Env:
        return Env(
            logger=JsonlLogger(log_path),
            transport=self.google,
            out=self.out,
            err=self.err,
            clock=lambda: NOW,
        )


def login_ok(s: Scenario) -> Callable[[Env], int]:
    write_client(s.gmail)
    s.out = BrowserTerminal()
    return lambda env: commands.login(s.gmail, ACCOUNT, env)


def login_code_refused(s: Scenario) -> Callable[[Env], int]:
    s.google.code_reply = ECHO_ERROR
    return login_ok(s)


def login_wide_scope(s: Scenario) -> Callable[[Env], int]:
    s.google.code_reply = WIDE_SCOPE
    return login_ok(s)


def login_api_error(s: Scenario) -> Callable[[Env], int]:
    s.google.profile_reply = ECHO_API_ERROR
    return login_ok(s)


def login_denied(s: Scenario) -> Callable[[Env], int]:
    write_client(s.gmail)
    s.out = BrowserTerminal(lambda q: {"error": "access_denied", "state": q["state"]})
    return lambda env: commands.login(s.gmail, ACCOUNT, env)


def login_bad_error_param(s: Scenario) -> Callable[[Env], int]:
    write_client(s.gmail)
    s.out = BrowserTerminal(lambda q: {"error": AUTH_CODE, "state": q["state"]})
    return lambda env: commands.login(s.gmail, ACCOUNT, env)


def status_ok(s: Scenario) -> Callable[[Env], int]:
    write_client(s.gmail)
    write_token(s.gmail, issued_at=NOW - timedelta(days=6))
    return lambda env: commands.status(s.gmail, env)


def status_revoked(s: Scenario) -> Callable[[Env], int]:
    s.google.refresh_reply = ECHO_ERROR
    return status_ok(s)


def status_other_refresh_error(s: Scenario) -> Callable[[Env], int]:
    s.google.refresh_reply = (500, {"error": ECHO})
    return status_ok(s)


def status_api_error(s: Scenario) -> Callable[[Env], int]:
    s.google.profile_reply = ECHO_API_ERROR
    return status_ok(s)


def status_unauthorized(s: Scenario) -> Callable[[Env], int]:
    s.google.profile_reply = (401, {"error": {"message": ECHO}})
    return status_ok(s)


def status_corrupt(s: Scenario) -> Callable[[Env], int]:
    run = status_ok(s)
    token_path(s.gmail).write_text(f'{{"version": 1, "refresh_token": "{REFRESH_TOKEN}"')
    return run


def status_wrong_scope(s: Scenario) -> Callable[[Env], int]:
    write_client(s.gmail)
    write_token(s.gmail, scope="https://mail.google.com/")
    return lambda env: commands.status(s.gmail, env)


def status_permissive(s: Scenario) -> Callable[[Env], int]:
    run = status_ok(s)
    token_path(s.gmail).chmod(0o644)
    return run


def status_two_accounts(s: Scenario) -> Callable[[Env], int]:
    run = status_ok(s)
    write_token(s.gmail, account="work", email=WORK_EMAIL, refresh_token=WORK_REFRESH_TOKEN)
    two_accounts(s.google).refresh_by_token[REFRESH_TOKEN] = ECHO_ERROR
    return run


def status_wrong_mailbox(s: Scenario) -> Callable[[Env], int]:
    s.google.profile_reply = profile_ok(f"{ECHO}@example.com")
    return status_ok(s)


def login_switches_mailbox(s: Scenario) -> Callable[[Env], int]:
    write_token(s.gmail, email=WORK_EMAIL)
    return login_ok(s)


def login_duplicate_mailbox(s: Scenario) -> Callable[[Env], int]:
    write_token(s.gmail, account="work", refresh_token=WORK_REFRESH_TOKEN)
    return login_ok(s)


def status_missing(s: Scenario) -> Callable[[Env], int]:
    write_client(s.gmail)
    return lambda env: commands.status(s.gmail, env)


def labels_ok(s: Scenario) -> Callable[[Env], int]:
    write_client(s.gmail)
    write_token(s.gmail)
    return lambda env: commands.labels(s.gmail, ACCOUNT, env)


def labels_extra_fields(s: Scenario) -> Callable[[Env], int]:
    # Fields the command does not use are never printed or logged, whatever they hold.
    s.google.labels_reply = (200, {"labels": [], "nextPageToken": ECHO, "error": ECHO})
    return labels_ok(s)


def labels_api_error(s: Scenario) -> Callable[[Env], int]:
    s.google.labels_reply = ECHO_API_ERROR
    return labels_ok(s)


def labels_unauthorized(s: Scenario) -> Callable[[Env], int]:
    s.google.labels_reply = (401, {"error": {"message": ECHO}})
    return labels_ok(s)


def labels_malformed(s: Scenario) -> Callable[[Env], int]:
    s.google.labels_reply = (200, {"labels": [{"id": ECHO + "\x00", "name": ECHO, "type": ECHO}]})
    return labels_ok(s)


def labels_revoked(s: Scenario) -> Callable[[Env], int]:
    s.google.refresh_reply = ECHO_ERROR
    return labels_ok(s)


SCENARIOS = [
    login_ok,
    login_code_refused,
    login_wide_scope,
    login_api_error,
    login_denied,
    login_bad_error_param,
    status_ok,
    status_revoked,
    status_other_refresh_error,
    status_api_error,
    status_unauthorized,
    status_corrupt,
    status_wrong_scope,
    status_permissive,
    status_two_accounts,
    status_wrong_mailbox,
    login_switches_mailbox,
    login_duplicate_mailbox,
    status_missing,
    labels_ok,
    labels_extra_fields,
    labels_api_error,
    labels_unauthorized,
    labels_malformed,
    labels_revoked,
]


def assert_no_secret(text: str, extra: tuple[str, ...] = ()) -> None:
    assert "SENTINEL" not in text  # every fake secret has it, so encoded forms are caught too
    for secret in (*SECRETS, *extra):
        assert secret not in text


@pytest.mark.parametrize("make", SCENARIOS, ids=[f.__name__ for f in SCENARIOS])
def test_no_secret_reaches_output_or_logs(
    tmp_path: Path,
    make: Callable[[Scenario], Callable[[Env], int]],
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    scenario = Scenario(make_gmail_config(tmp_path))
    run = make(scenario)
    log_path = tmp_path / "logs" / "steps.jsonl"

    run(scenario.env(log_path))
    if isinstance(scenario.out, BrowserTerminal) and scenario.out.thread is not None:
        scenario.out.join()

    # The PKCE verifier is a secret too: take it from what the fake Google received.
    verifiers = tuple(
        r.form["code_verifier"] for r in scenario.google.requests if "code_verifier" in r.form
    )
    captured = capfd.readouterr()
    log = log_path.read_text()
    assert log.strip(), "every run writes to the step log"
    for text in (scenario.out.getvalue(), scenario.err.getvalue(), captured.out, captured.err):
        assert_no_secret(text, verifiers)
    assert_no_secret(log, verifiers)
    assert_no_secret(caplog.text, verifiers)
    if isinstance(scenario.out, BrowserTerminal):
        assert_no_secret(" ".join(body for _, body in scenario.out.browser_saw), verifiers)


def test_the_login_flow_sends_secrets_only_to_the_token_endpoint(tmp_path: Path) -> None:
    scenario = Scenario(make_gmail_config(tmp_path))
    run = login_ok(scenario)
    run(scenario.env(tmp_path / "steps.jsonl"))
    exchange, profile = scenario.google.requests
    assert exchange.form["client_secret"] == CLIENT_SECRET
    assert profile.headers["Authorization"] == f"Bearer {ACCESS_TOKEN}"
    assert all(secret not in profile.url for secret in SECRETS)


def chain(exc: BaseException) -> str:
    """Every message and repr in an exception and its cause and context chain."""
    parts: list[str] = []
    current: BaseException | None = exc
    while current is not None:
        parts += [str(current), repr(current), repr(current.args)]
        current = current.__cause__ or current.__context__
    return "\n".join(parts)


CLIENT = ClientInfo(CLIENT_ID, Secret(CLIENT_SECRET))


@pytest.mark.parametrize(
    "reply", [ECHO_ERROR, (500, {"error": ECHO}), WIDE_SCOPE, (200, {"refresh_token": ECHO})]
)
def test_exceptions_from_the_token_endpoint_hold_no_secret(
    reply: tuple[int, dict[str, object]],
) -> None:
    google = FakeGoogle(code_reply=reply, refresh_reply=reply)
    http = GoogleHttp(google, lambda *args: None)
    pkce = Pkce.new()
    with pytest.raises(GmailAuthError) as exchange_error:
        exchange_code(http, CLIENT, Secret(AUTH_CODE), pkce, "http://127.0.0.1:1/")
    assert_no_secret(chain(exchange_error.value), (pkce.verifier.reveal(),))
    with pytest.raises(GmailAuthError) as refresh_error:
        refresh_access_token(http, CLIENT, Secret(REFRESH_TOKEN))
    assert_no_secret(chain(refresh_error.value))


class LeakyConnection:
    """An HTTPSConnection whose errors quote the request, as a careless library might."""

    def __init__(self, host: str, **kwargs: object) -> None:
        self.host = host

    def request(self, method: str, path: str, body: bytes | None, headers: dict[str, str]) -> None:
        raise OSError(f"connection reset while sending {body!r} with {headers!r}")

    def close(self) -> None:
        pass


def test_transport_errors_never_quote_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http.client, "HTTPSConnection", LeakyConnection)
    google_http = GoogleHttp(https_transport(1.0), lambda *args: None)
    with pytest.raises(GmailAuthError) as error:
        refresh_access_token(google_http, CLIENT, Secret(REFRESH_TOKEN))
    assert str(error.value) == "cannot reach oauth2.googleapis.com (OSError)"
    assert_no_secret(chain(error.value))
