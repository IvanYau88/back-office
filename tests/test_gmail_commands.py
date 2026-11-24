"""gmail-login, gmail-status, and gmail-labels end to end, against a fake Google and a
simulated browser."""

import io
import itertools
import json
import os
import socket
import stat
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from back_office.config import GmailAppMode, GmailConfig
from back_office.gmail import commands
from back_office.gmail.commands import EXIT_FAILED, EXIT_OK, Env
from back_office.gmail.errors import GoogleApiError
from back_office.gmail.policy import GMAIL_READONLY_SCOPE, LABELS_URL, PROFILE_URL, TOKEN_URL
from back_office.logs import MemoryLogger, StepStatus, StepType
from tests.fakes import make_gmail_config
from tests.gmail_fakes import (
    ACCOUNT,
    AUTH_CODE,
    CLIENT_ID,
    EMAIL,
    FRESH_ACCESS_TOKEN,
    INVALID_GRANT,
    NOW,
    REFRESH_TOKEN,
    WORK_ACCESS_TOKEN,
    WORK_EMAIL,
    WORK_REFRESH_TOKEN,
    BrowserTerminal,
    FakeGoogle,
    client_json,
    client_path,
    labels_ok,
    profile_ok,
    token_path,
    two_accounts,
    write_client,
    write_token,
)

LOGIN_AGAIN = f"Run `back-office gmail-login --account {ACCOUNT}` to sign in again."


@pytest.fixture
def gmail(tmp_path: Path) -> GmailConfig:
    return make_gmail_config(tmp_path)


def make_env(google: FakeGoogle, out: io.StringIO | None = None) -> tuple[Env, MemoryLogger]:
    logger = MemoryLogger()
    env = Env(
        logger=logger,
        transport=google,
        out=out or io.StringIO(),
        err=io.StringIO(),
        clock=lambda: NOW,
    )
    return env, logger


def text(stream: object) -> str:
    assert isinstance(stream, io.StringIO)
    return stream.getvalue()


def short_timeout(env: Env, seconds: float = 0.2) -> Env:
    return replace(env, login_timeout_s=seconds)


# --- gmail-login -------------------------------------------------------------------------


def test_login_runs_the_desktop_flow_and_stores_an_owner_only_token(gmail: GmailConfig) -> None:
    write_client(gmail)
    google = FakeGoogle()
    browser = BrowserTerminal()
    env, logger = make_env(google, browser)

    assert commands.login(gmail, ACCOUNT, env) == EXIT_OK
    browser.join()

    # The consent URL asks for exactly the read-only scope, with PKCE, on a 127.0.0.1 redirect.
    query = browser.consent_query
    assert query["scope"] == GMAIL_READONLY_SCOPE
    assert query["client_id"] == CLIENT_ID
    assert query["code_challenge_method"] == "S256"
    assert query["response_type"] == "code"
    assert query["redirect_uri"].startswith("http://127.0.0.1:")
    assert "client_secret" not in query
    assert "login_hint" not in query  # a new label: no account to preselect
    # The browser got a 404 for the favicon, then a plain page that points to the terminal.
    assert [status for status, _ in browser.browser_saw] == [404, 200]
    assert "Sign-in received" in browser.browser_saw[1][1]

    # The code exchange used the PKCE verifier and the same redirect URI.
    exchange = google.requests[0]
    assert exchange.url == TOKEN_URL
    assert exchange.form["code"] == AUTH_CODE
    assert exchange.form["redirect_uri"] == query["redirect_uri"]
    assert len(exchange.form["code_verifier"]) >= 43
    assert [r.url for r in google.requests] == [TOKEN_URL, PROFILE_URL]

    path = token_path(gmail)
    assert json.loads(path.read_text()) == {
        "version": 1,
        "account": ACCOUNT,
        "email": EMAIL,
        "scope": GMAIL_READONLY_SCOPE,
        "issued_at": NOW.isoformat(),
        "refresh_token": REFRESH_TOKEN,
    }
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(gmail.secrets_dir.stat().st_mode) == 0o700

    out = browser.getvalue()
    assert f"Signed in account '{ACCOUNT}' as {EMAIL}." in out
    assert "expires: about 2026-11-27 12:00 UTC (in 7 days)" in out
    assert [r.step_type for r in logger.records] == [
        StepType.HTTP_REQUEST,
        StepType.HTTP_REQUEST,
        StepType.TERMINAL,
    ]
    assert logger.records[-1].input == {"command": "gmail-login", "account": ACCOUNT}
    assert logger.records[-1].output == {"outcome": "signed_in"}
    assert logger.records[0].input == {
        "method": "POST",
        "host": "oauth2.googleapis.com",
        "path": "/token",
        "account": ACCOUNT,
    }


def test_signing_in_a_second_account_never_touches_the_first(gmail: GmailConfig) -> None:
    write_client(gmail)
    first = write_token(gmail, issued_at=NOW - timedelta(days=3))
    before = (first.read_bytes(), first.stat().st_mtime_ns)
    google = FakeGoogle(profile_reply=profile_ok(WORK_EMAIL))
    env, _ = make_env(google, BrowserTerminal())

    assert commands.login(gmail, "work", env) == EXIT_OK

    assert (first.read_bytes(), first.stat().st_mtime_ns) == before
    assert json.loads(token_path(gmail, "work").read_text())["email"] == WORK_EMAIL
    assert sorted(p.name for p in gmail.secrets_dir.iterdir()) == [
        "gmail-client.json",
        "gmail-token-personal.json",
        "gmail-token-work.json",
    ]


def test_signing_in_again_preselects_the_recorded_address(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail, issued_at=NOW - timedelta(days=8))
    browser = BrowserTerminal()
    env, _ = make_env(FakeGoogle(), browser)
    assert commands.login(gmail, ACCOUNT, env) == EXIT_OK
    assert browser.consent_query["login_hint"] == EMAIL
    assert f"sign in as {EMAIL}:" in browser.getvalue()
    assert json.loads(token_path(gmail).read_text())["issued_at"] == NOW.isoformat()


def test_login_reports_the_full_seven_days_while_the_clock_keeps_running(
    gmail: GmailConfig,
) -> None:
    write_client(gmail)
    browser = BrowserTerminal()
    env, _ = make_env(FakeGoogle(), browser)
    ticks = itertools.count()
    env.clock = lambda: NOW + timedelta(milliseconds=next(ticks))

    assert commands.login(gmail, ACCOUNT, env) == EXIT_OK
    browser.join()

    assert "(in 7 days)" in browser.getvalue()


def test_login_refuses_to_switch_a_label_to_another_mailbox(gmail: GmailConfig) -> None:
    write_client(gmail)
    path = write_token(gmail)
    before = path.read_bytes()
    google = FakeGoogle(profile_reply=profile_ok("someone@else.example"))
    env, _ = make_env(google, BrowserTerminal())
    assert commands.login(gmail, ACCOUNT, env) == EXIT_FAILED
    assert path.read_bytes() == before
    err = text(env.err)
    assert f"You signed in as someone@else.example, but account '{ACCOUNT}' is {EMAIL}." in err
    assert "Nothing was saved." in err


def test_login_refuses_one_mailbox_under_two_labels(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail)  # personal is captain@example.com
    env, _ = make_env(FakeGoogle(), BrowserTerminal())  # signs in as captain@example.com again
    assert commands.login(gmail, "work", env) == EXIT_FAILED
    assert not token_path(gmail, "work").exists()
    assert f"{EMAIL} is already signed in as account '{ACCOUNT}'" in text(env.err)


@pytest.mark.parametrize("unsafe", ["readable_by_others", "symlink"])
def test_login_skips_and_never_trusts_another_label_whose_token_file_is_unsafe(
    gmail: GmailConfig, tmp_path: Path, unsafe: str
) -> None:
    """Another label's token file that is world readable or a link cannot be compared, and what
    it says is not trusted. It must not stop this sign-in after the captain already consented
    in the browser: `gmail-status` is what reports it."""
    write_client(gmail)
    other = write_token(gmail, account="work")  # claims the address about to sign in
    if unsafe == "symlink":
        target = tmp_path / "elsewhere.json"
        other.rename(target)
        other.symlink_to(target)
    else:
        other.chmod(0o644)
    before = other.read_bytes()
    browser = BrowserTerminal()
    env, logger = make_env(FakeGoogle(), browser)

    assert commands.login(gmail, ACCOUNT, env) == EXIT_OK
    browser.join()

    assert json.loads(token_path(gmail).read_text())["email"] == EMAIL
    assert other.read_bytes() == before
    assert other.is_symlink() is (unsafe == "symlink")
    assert text(env.err) == ""
    assert logger.records[-1].output == {"outcome": "signed_in"}


@pytest.mark.parametrize(
    "label", ["../escape", "a/b", "Personal", "", "-x", "x" * 33, "work.json", "a b", "é"]
)
def test_login_refuses_a_label_that_is_not_a_plain_name(gmail: GmailConfig, label: str) -> None:
    write_client(gmail)
    google = FakeGoogle()
    env, _ = make_env(google, BrowserTerminal())
    assert commands.login(gmail, label, env) == EXIT_FAILED
    assert "is not allowed" in text(env.err)
    assert google.requests == []
    assert sorted(p.name for p in gmail.secrets_dir.iterdir()) == ["gmail-client.json"]
    assert not (gmail.secrets_dir.parent / "escape").exists()


@pytest.mark.parametrize(
    "scope",
    [
        "https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.send",
        "https://mail.google.com/",
        "https://www.googleapis.com/auth/gmail.modify",
        "openid",
    ],
)
def test_login_refuses_to_store_a_token_with_any_other_scope(
    gmail: GmailConfig, scope: str
) -> None:
    write_client(gmail)
    reply = (200, {"access_token": "a", "refresh_token": "r", "scope": scope})
    google = FakeGoogle(code_reply=reply)
    env, logger = make_env(google, BrowserTerminal())

    assert commands.login(gmail, ACCOUNT, env) == EXIT_FAILED

    assert not token_path(gmail).exists()
    assert "needs exactly https://www.googleapis.com/auth/gmail.readonly" in text(env.err)
    assert LOGIN_AGAIN in text(env.err)
    assert [r.url for r in google.requests] == [TOKEN_URL]  # no Gmail call with that token
    assert logger.records[-1].output["error"] == "ScopeError"


def test_login_refuses_a_token_that_lacks_the_scope(gmail: GmailConfig) -> None:
    write_client(gmail)
    google = FakeGoogle(code_reply=(200, {"access_token": "a", "refresh_token": "r", "scope": ""}))
    env, _ = make_env(google, BrowserTerminal())
    assert commands.login(gmail, ACCOUNT, env) == EXIT_FAILED
    assert not token_path(gmail).exists()
    assert "Google granted no scopes" in text(env.err)


def test_login_reports_a_declined_consent(gmail: GmailConfig) -> None:
    write_client(gmail)
    browser = BrowserTerminal(lambda q: {"error": "access_denied", "state": q["state"]})
    env, _ = make_env(FakeGoogle(), browser)
    assert commands.login(gmail, ACCOUNT, env) == EXIT_FAILED
    assert "you declined access" in text(env.err)
    assert not token_path(gmail).exists()


def test_login_ignores_a_redirect_with_the_wrong_state(gmail: GmailConfig) -> None:
    write_client(gmail)
    browser = BrowserTerminal(lambda q: {"code": AUTH_CODE, "state": "forged"})
    env, _ = make_env(FakeGoogle(), browser)
    assert commands.login(gmail, ACCOUNT, short_timeout(env, 1.0)) == EXIT_FAILED
    assert "No sign-in arrived" in text(env.err)
    browser.join()
    assert [status for status, _ in browser.browser_saw] == [404, 404]


def test_login_times_out_with_a_clear_message(gmail: GmailConfig) -> None:
    write_client(gmail)
    env, _ = make_env(FakeGoogle())  # nobody opens the URL
    assert commands.login(gmail, ACCOUNT, short_timeout(env)) == EXIT_FAILED
    assert "No sign-in arrived within 0.2 seconds" in text(env.err)


def test_login_maps_a_refused_code_to_a_login_error(gmail: GmailConfig) -> None:
    write_client(gmail)
    env, _ = make_env(FakeGoogle(code_reply=INVALID_GRANT), BrowserTerminal())
    assert commands.login(gmail, ACCOUNT, env) == EXIT_FAILED
    assert "Google refused the sign-in code (invalid_grant)" in text(env.err)
    assert not token_path(gmail).exists()


def test_login_with_a_rejected_client_says_to_check_the_client_file(gmail: GmailConfig) -> None:
    write_client(gmail)
    env, _ = make_env(FakeGoogle(code_reply=(401, {"error": "invalid_client"})), BrowserTerminal())
    assert commands.login(gmail, ACCOUNT, env) == EXIT_FAILED
    assert "(invalid_client). Check that the client file is the Desktop app client" in text(env.err)


def test_login_without_a_client_file_explains_where_to_put_it(gmail: GmailConfig) -> None:
    env, _ = make_env(FakeGoogle())
    assert commands.login(gmail, ACCOUNT, env) == EXIT_FAILED
    assert f"No OAuth client file at {client_path(gmail)}" in text(env.err)
    assert "Desktop app" in text(env.err)


def test_login_that_cannot_create_the_secrets_dir_fails_with_a_plain_message(
    gmail: GmailConfig, tmp_path: Path
) -> None:
    (tmp_path / "secrets").write_text("a file where the directory should be")
    blocked = replace(gmail, secrets_dir=tmp_path / "secrets" / "inner")
    env, logger = make_env(FakeGoogle())
    assert commands.login(blocked, ACCOUNT, env) == EXIT_FAILED
    assert f"error: cannot create or read {blocked.secrets_dir}" in text(env.err)
    assert logger.records[-1].output["error"] == "StorageError"


def test_login_that_cannot_open_the_loopback_listener_fails_with_a_plain_message(
    gmail: GmailConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_client(gmail)

    def no_socket(*args: object, **kwargs: object) -> None:
        raise OSError("address not available")

    monkeypatch.setattr(socket.socket, "bind", no_socket)
    env, logger = make_env(FakeGoogle())
    assert commands.login(gmail, ACCOUNT, env) == EXIT_FAILED
    assert "error: Could not listen on 127.0.0.1 for the sign-in (OSError)." in text(env.err)
    assert logger.records[-1].output["error"] == "LoginError"


def test_login_that_cannot_write_the_token_fails_with_a_plain_message(
    gmail: GmailConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_client(gmail)

    def disk_full(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", disk_full)
    env, logger = make_env(FakeGoogle(), BrowserTerminal())
    assert commands.login(gmail, ACCOUNT, env) == EXIT_FAILED
    assert f"error: Could not save the sign-in to {token_path(gmail)} (OSError)." in text(env.err)
    assert logger.records[-1].output["error"] == "StorageError"
    assert [p.name for p in gmail.secrets_dir.iterdir()] == ["gmail-client.json"]


def test_login_rejects_a_web_client(gmail: GmailConfig) -> None:
    write_client(gmail, client_json("web"))
    env, _ = make_env(FakeGoogle())
    assert commands.login(gmail, ACCOUNT, env) == EXIT_FAILED
    assert "Desktop app" in text(env.err)


GMAIL_API_DISABLED = (
    403,
    {
        "error": {
            "code": 403,
            "message": "Gmail API has not been used in project 1 before or it is disabled.",
            "status": "PERMISSION_DENIED",
            "errors": [{"reason": "accessNotConfigured", "domain": "usageLimits"}],
            "details": [{"@type": "google.rpc.ErrorInfo", "reason": "SERVICE_DISABLED"}],
        }
    },
)


def test_login_explains_a_disabled_gmail_api_and_saves_nothing(gmail: GmailConfig) -> None:
    write_client(gmail)
    env, _ = make_env(FakeGoogle(profile_reply=GMAIL_API_DISABLED), BrowserTerminal())
    assert commands.login(gmail, ACCOUNT, env) == EXIT_FAILED
    assert not token_path(gmail).exists()  # the address could not be verified
    assert text(env.err) == (
        "error: Gmail API error: HTTP 403 (PERMISSION_DENIED, SERVICE_DISABLED, "
        "accessNotConfigured). Enable the Gmail API in your Google Cloud project, "
        "then run it again.\n"
    )


def test_login_cancelled_with_ctrl_c(gmail: GmailConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    write_client(gmail)

    def interrupted(*args: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("back_office.gmail.oauth.LoopbackReceiver.wait_for_code", interrupted)
    env, logger = make_env(FakeGoogle())
    assert commands.login(gmail, ACCOUNT, env) == EXIT_FAILED
    assert "Sign-in cancelled" in text(env.err)
    assert logger.records[-1].output["error"] == "cancelled"


# --- gmail-status ------------------------------------------------------------------------


def test_status_reports_account_scope_and_age(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail, issued_at=NOW - timedelta(days=2, hours=3))
    google = FakeGoogle()
    env, logger = make_env(google)

    assert commands.status(gmail, env) == EXIT_OK

    assert text(env.out).splitlines() == [
        f"{ACCOUNT}: signed in as {EMAIL}",
        f"  scope: {GMAIL_READONLY_SCOPE}",
        "  signed in at: 2026-11-18 09:00 UTC (2 days ago)",
        "  expires: about 2026-11-25 09:00 UTC (in 4 days), because the Google app is in "
        "Testing status, where sign-ins last 7 days",
    ]
    assert text(env.err) == ""
    # Only the token refresh and the read-only profile endpoint are called.
    assert [(r.method, r.url) for r in google.requests] == [
        ("POST", TOKEN_URL),
        ("GET", PROFILE_URL),
    ]
    assert google.requests[0].form["grant_type"] == "refresh_token"
    assert logger.records[-1].output == {"accounts": {ACCOUNT: "signed_in"}}
    assert logger.records[-1].status is StepStatus.OK


def test_status_lists_every_account_with_its_own_state(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail, issued_at=NOW - timedelta(days=8))
    write_token(
        gmail,
        account="work",
        email=WORK_EMAIL,
        refresh_token=WORK_REFRESH_TOKEN,
        issued_at=NOW - timedelta(days=1),
    )
    google = two_accounts(FakeGoogle())
    google.refresh_by_token[REFRESH_TOKEN] = INVALID_GRANT
    env, logger = make_env(google)

    assert commands.status(gmail, env) == EXIT_FAILED

    assert text(env.out).splitlines() == [
        f"{ACCOUNT}: not signed in",
        f"  signed in at: 2026-11-12 12:00 UTC (8 days ago), as {EMAIL}",
        "  That is past the 7 day limit for apps in Testing status.",
        f"  Gmail account '{ACCOUNT}': Google no longer accepts your Gmail sign-in "
        "(invalid_grant): it expired, was revoked, or the OAuth client changed. "
        f"{LOGIN_AGAIN}",
        f"work: signed in as {WORK_EMAIL}",
        f"  scope: {GMAIL_READONLY_SCOPE}",
        "  signed in at: 2026-11-19 12:00 UTC (1 day ago)",
        "  expires: about 2026-11-26 12:00 UTC (in 6 days), because the Google app is in "
        "Testing status, where sign-ins last 7 days",
    ]
    assert logger.records[-1].output == {
        "accounts": {ACCOUNT: "TokenRevokedError", "work": "signed_in"}
    }
    accounts = [r.input["account"] for r in logger.records if r.step_type is StepType.HTTP_REQUEST]
    assert accounts == [ACCOUNT, "work", "work"]


def test_status_refuses_a_token_that_opens_another_mailbox(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail)
    env, logger = make_env(FakeGoogle(profile_reply=profile_ok("intruder@example.com")))
    assert commands.status(gmail, env) == EXIT_FAILED
    out = text(env.out)
    assert f"{ACCOUNT}: not signed in" in out
    assert f"now opens intruder@example.com, but it was made for {EMAIL}" in out
    assert LOGIN_AGAIN in out
    assert logger.records[-1].output == {"accounts": {ACCOUNT: "AccountMismatchError"}}


@pytest.mark.parametrize("email", ["", "no-at-sign", "two words@example.com", "a@b@c", 7])
def test_status_refuses_a_profile_without_a_valid_address(
    gmail: GmailConfig, email: object
) -> None:
    write_client(gmail)
    write_token(gmail)
    env, _ = make_env(FakeGoogle(profile_reply=(200, {"emailAddress": email})))
    assert commands.status(gmail, env) == EXIT_FAILED
    assert "no valid email address" in text(env.out)


def test_status_address_match_ignores_case(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail, email="Captain@Example.com")
    env, _ = make_env(FakeGoogle())
    assert commands.status(gmail, env) == EXIT_OK


@pytest.mark.parametrize(
    ("age", "warning"),
    [
        (timedelta(days=5, hours=1), "warning: this sign-in expires in 1 day."),
        (timedelta(days=6, hours=23), "warning: this sign-in expires in 1 hour."),
        (
            timedelta(days=6, hours=23, minutes=30),
            "warning: this sign-in expires in less than an hour.",
        ),
        (timedelta(days=7, hours=2), "warning: this sign-in is past the 7 day limit"),
    ],
)
def test_status_warns_as_the_testing_limit_approaches(
    gmail: GmailConfig, age: timedelta, warning: str
) -> None:
    write_client(gmail)
    write_token(gmail, issued_at=NOW - age)
    env, _ = make_env(FakeGoogle())
    assert commands.status(gmail, env) == EXIT_OK
    assert warning in text(env.out)
    assert f"Run `back-office gmail-login --account {ACCOUNT}` to renew it." in text(env.out)


def test_status_does_not_warn_early(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail, issued_at=NOW - timedelta(days=4))
    env, _ = make_env(FakeGoogle())
    assert commands.status(gmail, env) == EXIT_OK
    assert "warning" not in text(env.out)


def test_status_has_no_seven_day_limit_outside_testing(tmp_path: Path) -> None:
    gmail = make_gmail_config(tmp_path, mode=GmailAppMode.PRODUCTION)
    write_client(gmail)
    write_token(gmail, issued_at=NOW - timedelta(days=30))
    env, _ = make_env(FakeGoogle())
    assert commands.status(gmail, env) == EXIT_OK
    assert "no fixed expiry" in text(env.out)
    assert "warning" not in text(env.out)


def test_status_when_no_account_is_signed_in(gmail: GmailConfig) -> None:
    write_client(gmail)
    google = FakeGoogle()
    env, logger = make_env(google)
    assert commands.status(gmail, env) == EXIT_FAILED
    assert text(env.out) == "Gmail: no accounts signed in.\n"
    assert text(env.err) == (
        "Run `back-office gmail-login --account <label>` to sign in, for example "
        "`back-office gmail-login --account personal`.\n"
    )
    assert google.requests == []
    assert logger.records[-1].output["outcome"] == "not_signed_in"


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        "[]",
        '{"version": 1}',
        '{"version": 2, "scope": "x"}',
        "\x00\x01",
        json.dumps(
            {
                "version": 1,
                "account": "work",  # copied from another account's file
                "email": EMAIL,
                "scope": GMAIL_READONLY_SCOPE,
                "issued_at": NOW.isoformat(),
                "refresh_token": REFRESH_TOKEN,
            }
        ),
    ],
)
def test_status_with_a_corrupt_token_file(gmail: GmailConfig, content: str) -> None:
    write_client(gmail)
    write_token(gmail).write_text(content)
    google = FakeGoogle()
    env, logger = make_env(google)
    assert commands.status(gmail, env) == EXIT_FAILED
    assert f"token file {token_path(gmail)} is unreadable" in text(env.out)
    assert LOGIN_AGAIN in text(env.out)
    assert logger.records[-1].output == {"accounts": {ACCOUNT: "TokenCorruptError"}}
    assert google.requests == []


def test_status_with_a_stored_token_of_another_scope(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail, scope="https://mail.google.com/")
    google = FakeGoogle()
    env, _ = make_env(google)
    assert commands.status(gmail, env) == EXIT_FAILED
    assert "needs exactly" in text(env.out)
    assert LOGIN_AGAIN in text(env.out)
    assert google.requests == []


def test_status_refuses_a_refresh_that_widens_the_scope(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail)
    wide = (200, {"access_token": "a", "scope": "https://mail.google.com/"})
    google = FakeGoogle(refresh_reply=wide)
    env, _ = make_env(google)
    assert commands.status(gmail, env) == EXIT_FAILED
    assert "needs exactly" in text(env.out)
    assert [r.url for r in google.requests] == [TOKEN_URL]


def test_status_when_gmail_rejects_the_access_token(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail)
    env, _ = make_env(FakeGoogle(profile_reply=(401, {"error": {"code": 401}})))
    assert commands.status(gmail, env) == EXIT_FAILED
    assert f"{ACCOUNT}: not signed in" in text(env.out)
    assert LOGIN_AGAIN in text(env.out)


def test_status_when_the_client_was_deleted(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail)
    env, _ = make_env(FakeGoogle(refresh_reply=(401, {"error": "invalid_client"})))
    assert commands.status(gmail, env) == EXIT_FAILED
    assert "(invalid_client)" in text(env.out)
    assert LOGIN_AGAIN in text(env.out)


def test_status_when_google_is_unreachable(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail)
    env, logger = make_env(FakeGoogle(refresh_reply=GoogleApiError("cannot reach host (OSError)")))
    assert commands.status(gmail, env) == EXIT_FAILED
    assert text(env.out).splitlines() == [
        f"{ACCOUNT}: error",
        "  error: cannot reach host (OSError)",
    ]
    assert logger.records[0].status is StepStatus.ERROR


def test_status_refuses_a_too_permissive_token_file(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail).chmod(0o644)
    google = FakeGoogle()
    env, _ = make_env(google)
    assert commands.status(gmail, env) == EXIT_FAILED
    assert f"Run: chmod 600 {token_path(gmail)}" in text(env.out)
    assert google.requests == []


# --- gmail-labels ------------------------------------------------------------------------


def test_labels_lists_ids_types_and_names_read_only(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail)
    google = FakeGoogle()
    env, logger = make_env(google)

    assert commands.labels(gmail, ACCOUNT, env) == EXIT_OK

    # System labels first, then user labels, each by name. The id is what a folder entry takes.
    assert text(env.out).splitlines() == [
        f"Gmail labels for account '{ACCOUNT}' ({EMAIL}):",
        "",
        "  id                type    name",
        "  CATEGORY_UPDATES  system  CATEGORY_UPDATES",
        "  INBOX             system  INBOX",
        "  UNREAD            system  UNREAD",
        "  Label_12          user    accounts/2026",
        "  Label_7           user    Receipts",
        "",
        "3 system labels, made by Gmail, and 2 user labels, made by you.",
        "A folder in [[decision.cloud.sources]] is a label id from this list, not its name.",
    ]
    assert text(env.err) == ""
    # A token refresh, the mailbox check, and one read of the label list. Nothing else.
    assert [(r.method, r.url) for r in google.requests] == [
        ("POST", TOKEN_URL),
        ("GET", PROFILE_URL),
        ("GET", LABELS_URL),
    ]
    assert google.requests[2].headers["Authorization"] == f"Bearer {FRESH_ACCESS_TOKEN}"
    http = [r for r in logger.records if r.step_type is StepType.HTTP_REQUEST]
    assert [r.input for r in http][-1] == {
        "method": "GET",
        "host": "gmail.googleapis.com",
        "path": "/gmail/v1/users/me/labels",
        "account": ACCOUNT,
    }
    assert [r.output for r in http][-1] == {"http_status": 200}
    last = logger.records[-1]
    assert last.step_type is StepType.TERMINAL
    assert last.input == {"command": "gmail-labels", "account": ACCOUNT}
    assert last.output == {"outcome": "listed", "labels": {"system": 3, "user": 2}}
    assert last.status is StepStatus.OK
    # Label names are not logged: the step log holds only requests and counts.
    assert "Receipts" not in json.dumps([r.to_json() for r in logger.records])


def test_labels_reads_only_the_named_account(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail)
    write_token(gmail, account="work", email=WORK_EMAIL, refresh_token=WORK_REFRESH_TOKEN)
    google = two_accounts(FakeGoogle())
    google.labels_by_token[WORK_ACCESS_TOKEN] = labels_ok(
        [{"id": "Label_3", "name": "Clients", "type": "user"}]
    )
    env, _ = make_env(google)

    assert commands.labels(gmail, "work", env) == EXIT_OK

    out = text(env.out)
    assert f"Gmail labels for account 'work' ({WORK_EMAIL}):" in out
    assert "  Label_3  user    Clients" in out
    assert "0 system labels, made by Gmail, and 1 user label, made by you." in out
    assert "Receipts" not in out
    assert google.requests[0].form["refresh_token"] == WORK_REFRESH_TOKEN
    assert {r.headers.get("Authorization") for r in google.requests[1:]} == {
        f"Bearer {WORK_ACCESS_TOKEN}"
    }


def test_labels_escapes_a_name_that_could_drive_the_terminal(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail)
    name = "\x1b[2J\x1b[31mBills\u202eexe.txt\nINBOX"
    env, _ = make_env(
        FakeGoogle(labels_reply=labels_ok([{"id": "Label_9", "name": name, "type": "user"}]))
    )

    assert commands.labels(gmail, ACCOUNT, env) == EXIT_OK

    out = text(env.out)
    assert "  Label_9  user    \\x1b[2J\\x1b[31mBills\\u202eexe.txt\\nINBOX" in out.splitlines()
    assert "\x1b" not in out
    assert "\u202e" not in out


def test_labels_for_an_account_that_is_not_signed_in(gmail: GmailConfig) -> None:
    write_client(gmail)
    google = FakeGoogle()
    env, logger = make_env(google)

    assert commands.labels(gmail, ACCOUNT, env) == EXIT_FAILED

    assert text(env.out) == ""
    assert f"Run `back-office gmail-login --account {ACCOUNT}` to sign in." in text(env.err)
    assert google.requests == []
    assert logger.records[-1].output["error"] == "TokenMissingError"
    assert logger.records[-1].input == {"command": "gmail-labels", "account": ACCOUNT}


@pytest.mark.parametrize("label", ["", "Personal", "../x", "a b"])
def test_labels_refuses_an_account_label_that_is_not_a_plain_name(
    gmail: GmailConfig, label: str
) -> None:
    google = FakeGoogle()
    env, _ = make_env(google)
    assert commands.labels(gmail, label, env) == EXIT_FAILED
    assert "is not allowed" in text(env.err)
    assert google.requests == []


def test_labels_never_reads_a_mailbox_other_than_the_one_recorded(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail)
    google = FakeGoogle(profile_reply=profile_ok("intruder@example.com"))
    env, _ = make_env(google)

    assert commands.labels(gmail, ACCOUNT, env) == EXIT_FAILED

    assert f"now opens intruder@example.com, but it was made for {EMAIL}" in text(env.err)
    assert LABELS_URL not in [r.url for r in google.requests]
    assert text(env.out) == ""


def test_labels_when_gmail_rejects_the_access_token(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail)
    env, logger = make_env(FakeGoogle(labels_reply=(401, {"error": {"code": 401}})))
    assert commands.labels(gmail, ACCOUNT, env) == EXIT_FAILED
    assert LOGIN_AGAIN in text(env.err)
    assert logger.records[-1].output["error"] == "TokenRevokedError"


def test_labels_reports_a_gmail_api_error_by_its_reason_code(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail)
    reply = (403, {"error": {"code": 403, "message": "free text", "status": "PERMISSION_DENIED"}})
    env, _ = make_env(FakeGoogle(labels_reply=reply))
    assert commands.labels(gmail, ACCOUNT, env) == EXIT_FAILED
    assert text(env.err) == "error: Gmail API error: HTTP 403 (PERMISSION_DENIED).\n"


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"labels": "INBOX"}, "had no list of labels"),
        ({"labels": ["INBOX"]}, "a label that is not an object"),
        ({"labels": [{"name": "INBOX", "type": "system"}]}, "a label id that is not plain text"),
        ({"labels": [{"id": "IN\x1bBOX", "name": "x", "type": "system"}]}, "not plain text"),
        ({"labels": [{"id": " INBOX", "name": "x", "type": "system"}]}, "not plain text"),
        ({"labels": [{"id": "INBOX", "type": "system"}]}, "a label with no name"),
        ({"labels": [{"id": "INBOX", "name": 7, "type": "system"}]}, "a label with no name"),
        ({"labels": [{"id": "INBOX", "name": "INBOX"}]}, "neither system nor user"),
        ({"labels": [{"id": "INBOX", "name": "INBOX", "type": "SYSTEM"}]}, "neither system"),
    ],
)
def test_labels_refuses_a_malformed_label_list(
    gmail: GmailConfig, data: dict[str, object], message: str
) -> None:
    write_client(gmail)
    write_token(gmail)
    env, logger = make_env(FakeGoogle(labels_reply=(200, data)))
    assert commands.labels(gmail, ACCOUNT, env) == EXIT_FAILED
    assert message in text(env.err)
    assert text(env.out) == ""
    assert logger.records[-1].output["error"] == "GoogleApiError"


def test_labels_with_no_labels_at_all(gmail: GmailConfig) -> None:
    write_client(gmail)
    write_token(gmail)
    env, _ = make_env(FakeGoogle(labels_reply=(200, {})))
    assert commands.labels(gmail, ACCOUNT, env) == EXIT_OK
    assert text(env.out).splitlines()[2:] == [
        "  id  type    name",
        "",
        "0 system labels, made by Gmail, and 0 user labels, made by you.",
        "A folder in [[decision.cloud.sources]] is a label id from this list, not its name.",
    ]
