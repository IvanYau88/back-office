"""The Gmail builder: content for `decide()` from a fetched message, with the source bound to it."""

import base64
from typing import Any

import pytest

from back_office.decide.source import MailSource
from back_office.gmail.content import MAX_PARTS, message_content, thread_content
from back_office.gmail.errors import GoogleApiError
from tests.gmail_fakes import fetched


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def message(**fields: Any) -> dict[str, Any]:
    return {"id": "m1", "labelIds": ["INBOX"], **fields}


def test_the_source_is_the_fetching_account_and_the_api_label_ids() -> None:
    content = message_content(fetched("work", message(labelIds=["INBOX", "Label_7", "UNREAD"])))
    assert content.source == MailSource("work", frozenset({"INBOX", "Label_7", "UNREAD"}))


def test_a_message_without_label_ids_has_no_labels() -> None:
    assert message_content(fetched("work", {"id": "m1"})).source == MailSource("work")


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
    text = message_content(fetched("work", resource)).text
    assert text == "From: billing@example.com\nSubject: Invoice 42\n\nPay by Friday.\nThanks, Ana"


def test_the_snippet_stands_in_when_there_is_no_plain_body() -> None:
    resource = message(
        snippet="Short preview",
        payload={"mimeType": "text/html", "body": {"data": b64("<b>x</b>")}},
    )
    assert message_content(fetched("work", resource)).text == "Short preview"


def test_the_text_is_never_in_the_repr() -> None:
    content = message_content(fetched("work", message(snippet="CANARY-BODY")))
    assert "CANARY-BODY" not in repr(content)


def test_a_thread_holds_every_message_and_every_label() -> None:
    thread = [
        fetched("work", message(labelIds=["Label_7"], snippet="first")),
        fetched("work", message(id="m2", labelIds=["INBOX", "SENT"], snippet="second")),
    ]
    content = thread_content(thread)
    assert content.source == MailSource("work", frozenset({"Label_7", "INBOX", "SENT"}))
    assert content.text == "first\n\n---\n\nsecond"


@pytest.mark.parametrize("bad", ["personal", message(), {"messages": [message()]}, None, 3])
def test_content_is_built_only_from_a_fetched_message_never_a_label_or_a_resource(
    bad: Any,
) -> None:
    with pytest.raises(TypeError, match="fetched"):
        message_content(bad)
    with pytest.raises(TypeError, match="fetched"):
        thread_content([bad])
    with pytest.raises(TypeError):
        message_content("personal", message())  # type: ignore[call-arg, arg-type]


def test_a_thread_is_refused_when_its_messages_come_from_two_mailboxes() -> None:
    mixed = [fetched("personal", message()), fetched("work", message(id="m2"))]
    with pytest.raises(ValueError, match="one mailbox"):
        thread_content(mixed)


@pytest.mark.parametrize(
    "label_ids",
    ["INBOX", {"INBOX": 1}, [3], [""], [" INBOX"], ["IN\nBOX"], ["x" * 256], [None]],
)
def test_malformed_label_ids_are_refused_not_guessed(label_ids: Any) -> None:
    with pytest.raises(GoogleApiError, match="label"):
        message_content(fetched("work", message(labelIds=label_ids)))


def test_a_thread_with_no_messages_is_refused() -> None:
    with pytest.raises(ValueError, match="thread"):
        thread_content([])


@pytest.mark.parametrize("thread", [{}, {"messages": []}, "t1", None])
def test_a_thread_is_a_sequence_of_fetched_messages_never_a_resource(thread: Any) -> None:
    with pytest.raises(TypeError, match="thread"):
        thread_content(thread)
    with pytest.raises(TypeError, match="thread"):
        thread_content(fetched("work", message()))  # type: ignore[arg-type]


def test_a_body_that_is_not_base64url_is_refused() -> None:
    resource = message(payload={"mimeType": "text/plain", "body": {"data": "a"}})
    with pytest.raises(GoogleApiError, match="base64url"):
        message_content(fetched("work", resource))


def test_a_message_with_too_many_parts_is_refused() -> None:
    part = {"mimeType": "text/plain", "body": {"data": b64("x")}}
    resource = message(payload={"mimeType": "multipart/mixed", "parts": [part] * MAX_PARTS})
    with pytest.raises(GoogleApiError, match="too many parts"):
        message_content(fetched("work", resource))


def test_a_thread_is_read_once_so_its_text_and_its_account_are_the_same_messages() -> None:
    """Opus review gap D: `thread_content` used to walk its argument twice, once for the text and
    once for the account. A list that yields work mail the first time and personal mail the
    second time made `Content` holding work text but sourced as `personal`."""
    work = fetched("work", message(snippet="WORK-CANARY"))
    personal = fetched("personal", message(snippet="personal note"))

    class Shifty(list[Any]):
        def __init__(self) -> None:
            super().__init__([work])
            self.passes = 0

        def __iter__(self) -> Any:
            self.passes += 1
            return iter([work] if self.passes == 1 else [personal])

    content = thread_content(Shifty())
    assert "WORK-CANARY" in content.text
    assert content.source == MailSource("work", frozenset({"INBOX"}))
