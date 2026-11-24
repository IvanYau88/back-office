"""The one scope and the one host list, and the guards built on them."""

import pickle

import pytest

from back_office.gmail.client import GmailClient, read_profile
from back_office.gmail.errors import NetworkPolicyError, ScopeError
from back_office.gmail.http import GoogleHttp
from back_office.gmail.oauth import AccessToken
from back_office.gmail.policy import (
    ALLOWED_HOSTS,
    AUTH_URL,
    GMAIL_READONLY_SCOPE,
    MESSAGES_URL,
    PROFILE_URL,
    TOKEN_URL,
    check_get_url,
    check_message_id,
    check_url,
    message_url,
    require_readonly_scope,
)
from back_office.gmail.secret import REDACTED, Secret
from tests.gmail_fakes import FakeGoogle


def test_the_scope_is_gmail_readonly() -> None:
    assert GMAIL_READONLY_SCOPE == "https://www.googleapis.com/auth/gmail.readonly"


def test_the_host_list_is_google_oauth_and_gmail_only() -> None:
    assert {"oauth2.googleapis.com", "gmail.googleapis.com"} == ALLOWED_HOSTS
    assert check_url(TOKEN_URL) == TOKEN_URL
    assert check_url(PROFILE_URL) == PROFILE_URL


@pytest.mark.parametrize(
    "url",
    [
        "http://oauth2.googleapis.com/token",
        "https://evil.example/token",
        "https://oauth2.googleapis.com.evil.example/token",
        "https://oauth2.googleapis.com@evil.example/token",
        "https://user@oauth2.googleapis.com/token",
        "https://oauth2.googleapis.com:8443/token",
        "https://oauth2.googleapis.com:443/token",
        "https://oauth2.googleapis.com/token?access_token=x",
        "https://gmail.googleapis.com/x#frag",
        "https://www.googleapis.com/gmail/v1/users/me/profile",
        "https://[::1/",
        AUTH_URL,  # the browser opens the consent page; this code never contacts it
    ],
)
def test_every_other_url_is_refused(url: str) -> None:
    with pytest.raises(NetworkPolicyError):
        check_url(url)


def test_google_http_checks_the_url_before_the_transport_sees_it() -> None:
    google = FakeGoogle()
    http = GoogleHttp(google, lambda *args: None)
    with pytest.raises(NetworkPolicyError):
        http.post_form("https://evil.example/token", {"a": "b"})
    with pytest.raises(NetworkPolicyError):
        http.get_json("https://evil.example/", Secret("t"))
    assert google.requests == []


@pytest.mark.parametrize(
    "scopes",
    [
        set(),
        {"https://www.googleapis.com/auth/gmail.modify"},
        {GMAIL_READONLY_SCOPE, "https://www.googleapis.com/auth/gmail.send"},
        {GMAIL_READONLY_SCOPE, "https://mail.google.com/"},
        {GMAIL_READONLY_SCOPE, "openid"},
    ],
)
def test_only_exactly_the_readonly_scope_is_accepted(scopes: set[str]) -> None:
    with pytest.raises(ScopeError, match="needs exactly"):
        require_readonly_scope(scopes)


def test_a_gmail_client_cannot_be_built_with_another_scope() -> None:
    http = GoogleHttp(FakeGoogle(), lambda *args: None)
    with pytest.raises(ScopeError):
        AccessToken(Secret("t"), frozenset({"https://mail.google.com/"}))
    # Even a token object forged past its own check is refused by the client.
    forged = object.__new__(AccessToken)
    object.__setattr__(forged, "value", Secret("t"))
    object.__setattr__(forged, "scopes", frozenset({"https://mail.google.com/"}))
    with pytest.raises(ScopeError):
        GmailClient(http, forged, "personal", "captain@example.com")
    with pytest.raises(ScopeError):
        read_profile(http, forged)
    with pytest.raises(TypeError):
        GmailClient(http, "a raw token", "personal", "captain@example.com")  # type: ignore[arg-type]
    good = AccessToken(Secret("t"), frozenset({GMAIL_READONLY_SCOPE}))
    assert read_profile(http, good).email


def test_the_gmail_client_only_reads() -> None:
    public = {name for name in vars(GmailClient) if not name.startswith("_")}
    assert public == {"account", "address", "labels", "message", "profile", "scopes", "unread"}


def test_a_secret_never_prints_its_value() -> None:
    secret = Secret("hunter2-SENTINEL")
    for shown in (str(secret), repr(secret), f"{secret}", f"{secret!r}", f"{secret:>30}"):
        assert "hunter2" not in shown
    assert REDACTED in str(secret)
    assert "hunter2" not in repr(AccessToken(secret, frozenset({GMAIL_READONLY_SCOPE})))
    assert secret.reveal() == "hunter2-SENTINEL"
    with pytest.raises(TypeError):
        pickle.dumps(secret)
    with pytest.raises(ValueError, match="non-empty"):
        Secret("")


def test_a_get_url_may_carry_only_allow_listed_query_keys() -> None:
    ok = f"{MESSAGES_URL}?q=is%3Aunread&maxResults=5&metadataHeaders=From&metadataHeaders=Date"
    assert check_get_url(ok) == ok
    assert check_get_url(PROFILE_URL) == PROFILE_URL


@pytest.mark.parametrize(
    "url",
    [
        f"{MESSAGES_URL}?access_token=x",
        f"{MESSAGES_URL}?q=a&includeSpamTrash=true",
        f"{MESSAGES_URL}?q=a#frag",
        f"{MESSAGES_URL}?q",
        "https://evil.example/gmail/v1/users/me/messages?q=a",
        "http://gmail.googleapis.com/gmail/v1/users/me/messages?q=a",
    ],
)
def test_a_get_url_with_anything_else_is_refused(url: str) -> None:
    with pytest.raises(NetworkPolicyError):
        check_get_url(url)


def test_a_post_can_never_carry_a_query() -> None:
    google = FakeGoogle()
    http = GoogleHttp(google, lambda *args: None)
    with pytest.raises(NetworkPolicyError):
        http.post_form(f"{TOKEN_URL}?q=a", {"a": "b"})
    assert google.requests == []


@pytest.mark.parametrize("bad", ["", "../profile", "a/b", "a?b", "a b", "x" * 129, 5, None])
def test_a_message_id_is_plain_id_characters(bad: object) -> None:
    with pytest.raises(NetworkPolicyError):
        check_message_id(bad)


def test_a_message_url_is_under_the_messages_endpoint() -> None:
    assert message_url("18c-AB_9") == f"{MESSAGES_URL}/18c-AB_9"
    with pytest.raises(NetworkPolicyError):
        message_url("../labels")
