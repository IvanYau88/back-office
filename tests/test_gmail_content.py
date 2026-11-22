"""The Gmail builder: content for `decide()` from an API resource, with the source bound to it."""

import base64
from typing import Any

import pytest

from back_office.decide.source import MailSource
from back_office.gmail.content import MAX_PARTS, message_content, thread_content
from back_office.gmail.errors import AccountLabelError, GoogleApiError


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def message(**fields: Any) -> dict[str, Any]:
    return {"id": "m1", "labelIds": ["INBOX"], **fields}


def test_the_source_is_the_fetching_account_and_the_api_label_ids() -> None:
    content = message_content("work", message(labelIds=["INBOX", "Label_7", "UNREAD"]))
    assert content.source == MailSource("work", frozenset({"INBOX", "Label_7", "UNREAD"}))


def test_a_message_without_label_ids_has_no_labels() -> None:
    assert message_content("work", {"id": "m1"}).source == MailSource("work")


def test_the_text_holds_the_kept_headers_and_the_plain_body() -> None:
    resource = message(
        payload={
            "mimeType": "multipart/mixed",
            "headers": [
                {"name": "subject", "value": "Invoice 42"},
                {"name": "From", "value": "billing@example.com"},
                {"name": "X-Gmail-Labels", "value": "Label_7"},
                {"name": "Received", "value": "from somewhere"},
            ],
            "parts": [
                {
                    "mimeType": "multipart/alternative",
                    "parts": [
                        {"mimeType": "text/plain", "body": {"data": b64("Pay by Friday.")}},
                        {"mimeType": "text/html", "body": {"data": b64("<p>Pay by Friday.</p>")}},
                    ],
                },
                {"mimeType": "text/plain", "body": {"data": b64("Thanks, Ana")}},
            ],
        }
    )
    text = message_content("work", resource).text
    assert text == "From: billing@example.com\nSubject: Invoice 42\n\nPay by Friday.\nThanks, Ana"


def test_the_snippet_stands_in_when_there_is_no_plain_body() -> None:
    resource = message(
        snippet="Short preview",
        payload={"mimeType": "text/html", "body": {"data": b64("<b>x</b>")}},
    )
    assert message_content("work", resource).text == "Short preview"


def test_the_text_is_never_in_the_repr() -> None:
    content = message_content("work", message(snippet="CANARY-BODY"))
    assert "CANARY-BODY" not in repr(content)


def test_a_thread_holds_every_message_and_every_label() -> None:
    thread = {
        "id": "t1",
        "messages": [
            message(labelIds=["Label_7"], snippet="first"),
            message(labelIds=["INBOX", "SENT"], snippet="second"),
        ],
    }
    content = thread_content("work", thread)
    assert content.source == MailSource("work", frozenset({"Label_7", "INBOX", "SENT"}))
    assert content.text == "first\n\n---\n\nsecond"


@pytest.mark.parametrize("account", ["", "Work", "../work", "a b", 3])
def test_the_account_must_be_a_valid_label(account: Any) -> None:
    with pytest.raises(AccountLabelError):
        message_content(account, message())
    with pytest.raises(AccountLabelError):
        thread_content(account, {"messages": [message()]})


@pytest.mark.parametrize(
    "label_ids",
    ["INBOX", {"INBOX": 1}, [3], [""], [" INBOX"], ["IN\nBOX"], ["x" * 256], [None]],
)
def test_malformed_label_ids_are_refused_not_guessed(label_ids: Any) -> None:
    with pytest.raises(GoogleApiError, match="label"):
        message_content("work", message(labelIds=label_ids))


@pytest.mark.parametrize("thread", [{}, {"messages": []}, {"messages": "m1"}, "t1", None])
def test_a_thread_with_no_messages_is_refused(thread: Any) -> None:
    with pytest.raises(GoogleApiError, match="thread"):
        thread_content("work", thread)


@pytest.mark.parametrize("bad", [None, "m1", ["m1"]])
def test_a_message_that_is_not_an_object_is_refused(bad: Any) -> None:
    with pytest.raises(GoogleApiError, match="message"):
        message_content("work", bad)
    with pytest.raises(GoogleApiError, match="message"):
        thread_content("work", {"messages": [bad]})


def test_a_body_that_is_not_base64url_is_refused() -> None:
    resource = message(payload={"mimeType": "text/plain", "body": {"data": "a"}})
    with pytest.raises(GoogleApiError, match="base64url"):
        message_content("work", resource)


def test_a_message_with_too_many_parts_is_refused() -> None:
    part = {"mimeType": "text/plain", "body": {"data": b64("x")}}
    resource = message(payload={"mimeType": "multipart/mixed", "parts": [part] * MAX_PARTS})
    with pytest.raises(GoogleApiError, match="too many parts"):
        message_content("work", resource)
