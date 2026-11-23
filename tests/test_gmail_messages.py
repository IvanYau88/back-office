"""The read-only message calls of the Gmail client: list unread, and read one message."""

from urllib.parse import parse_qs, urlsplit

import pytest

from back_office.gmail.client import MAX_UNREAD, UNREAD_QUERY, GmailClient
from back_office.gmail.errors import GoogleApiError, NetworkPolicyError, TokenRevokedError
from back_office.gmail.http import GoogleHttp
from back_office.gmail.oauth import AccessToken
from back_office.gmail.policy import GMAIL_READONLY_SCOPE, MESSAGES_URL
from back_office.gmail.secret import Secret
from tests.gmail_fakes import FakeGoogle, message_resource, unread_ok


def client_for(google: FakeGoogle) -> GmailClient:
    token = AccessToken(Secret("t"), frozenset({GMAIL_READONLY_SCOPE}))
    return GmailClient(GoogleHttp(google, lambda *args: None), token)


def test_unread_lists_ids_with_one_fixed_search() -> None:
    google = FakeGoogle().add_messages(message_resource("a1"), message_resource("b2"))
    page = client_for(google).unread(7)
    assert [(m.id, m.thread_id) for m in page.messages] == [("a1", "t-a1"), ("b2", "t-b2")]
    assert not page.more
    (request,) = google.requests
    parts = urlsplit(request.url)
    assert request.method == "GET"
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == MESSAGES_URL
    assert parse_qs(parts.query) == {"q": [UNREAD_QUERY], "maxResults": ["7"]}


def test_an_empty_inbox_has_no_messages_key() -> None:
    page = client_for(FakeGoogle(unread_reply=unread_ok())).unread()
    assert page.messages == ()
    assert not page.more


def test_unread_says_when_there_is_more() -> None:
    google = FakeGoogle(unread_reply=unread_ok("a1", more=True))
    assert client_for(google).unread(1).more


@pytest.mark.parametrize("limit", [0, -1, MAX_UNREAD + 1, True, 2.5, "5"])
def test_unread_refuses_a_bad_limit_before_any_request(limit: object) -> None:
    google = FakeGoogle()
    with pytest.raises(ValueError, match="limit"):
        client_for(google).unread(limit)  # type: ignore[arg-type]
    assert google.requests == []


@pytest.mark.parametrize(
    "data",
    [
        {"messages": "nope"},
        {"messages": ["nope"]},
        {"messages": [{"id": "../x", "threadId": "t"}]},
        {"messages": [{"id": "a1"}]},
        {"messages": [{"id": 5, "threadId": "t"}]},
    ],
)
def test_unread_refuses_a_malformed_list(data: dict[str, object]) -> None:
    with pytest.raises(GoogleApiError):
        client_for(FakeGoogle(unread_reply=(200, data))).unread()


def test_message_reads_the_full_resource() -> None:
    resource = message_resource("a1", body="Please call me.")
    google = FakeGoogle().add_messages(resource)
    assert client_for(google).message("a1") == resource
    (request,) = google.requests
    assert request.method == "GET"
    assert parse_qs(urlsplit(request.url).query) == {"format": ["full"]}


def test_message_headers_only_asks_for_metadata_and_gets_no_body() -> None:
    google = FakeGoogle().add_messages(message_resource("a1", subject="Hi", body="SECRET BODY"))
    resource = client_for(google).message("a1", headers_only=True)
    query = parse_qs(urlsplit(google.requests[0].url).query)
    assert query["format"] == ["metadata"]
    assert set(query["metadataHeaders"]) == {"From", "To", "Subject", "Date"}
    assert "parts" not in resource["payload"]  # type: ignore[operator]


def test_message_refuses_an_id_that_could_change_the_path() -> None:
    google = FakeGoogle()
    for bad in ("../labels", "a/b", "a?format=raw", ""):
        with pytest.raises(NetworkPolicyError):
            client_for(google).message(bad)
    assert google.requests == []


def test_message_refuses_an_answer_about_another_message() -> None:
    google = FakeGoogle()
    google.messages["a1"] = (200, message_resource("zz"))
    with pytest.raises(GoogleApiError, match="different message"):
        client_for(google).message("a1")


def test_a_rejected_token_is_a_sign_in_problem() -> None:
    google = FakeGoogle(unread_reply=(401, {"error": {"status": "UNAUTHENTICATED"}}))
    with pytest.raises(TokenRevokedError):
        client_for(google).unread()


def test_an_api_error_carries_codes_only_never_free_text() -> None:
    echo = "ECHOED-MAIL-TEXT"
    google = FakeGoogle()
    google.messages["a1"] = (404, {"error": {"status": "NOT_FOUND", "message": echo}})
    with pytest.raises(GoogleApiError) as error:
        client_for(google).message("a1")
    assert echo not in str(error.value)
    assert "NOT_FOUND" in str(error.value)


def test_reads_send_only_get_requests() -> None:
    google = FakeGoogle().add_messages(message_resource("a1"))
    gmail = client_for(google)
    gmail.unread()
    gmail.message("a1")
    gmail.message("a1", headers_only=True)
    assert {r.method for r in google.requests} == {"GET"}
