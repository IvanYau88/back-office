"""Turn a Gmail API message or thread resource into `Content` for `decide()`.

This is the one module that gives content a source. The source is the account label the mail
was fetched with and the `labelIds` the API returned, nothing else. Headers, the snippet, and
body text go into the text to judge and never into the source, so an email cannot pick where
it is attributed. A thread's source holds the label ids of every message in it, so the
strictest rule in the switch covers the whole thread.

It reads only a resource that fetch code already has. It makes no request.
"""

import base64
import binascii
from collections.abc import Mapping

from back_office.decide.source import _CONTENT_MINT, Content, MailSource, check_folder
from back_office.gmail.errors import GoogleApiError
from back_office.gmail.storage import check_label

# The headers kept in the text to judge, in this order. They are text, never a source.
TEXT_HEADERS = ("From", "To", "Cc", "Date", "Subject")
MAX_PARTS = 200  # a message with more MIME parts than this is refused, not walked


def message_content(account: str, message: Mapping[str, object]) -> Content:
    """Content for one `users.messages.get` resource (format `full`) fetched with `account`."""
    check_label(account)
    labels = _label_ids(message)
    return Content(_message_text(message), MailSource(account, labels), _mint=_CONTENT_MINT)


def thread_content(account: str, thread: Mapping[str, object]) -> Content:
    """Content for one `users.threads.get` resource (format `full`) fetched with `account`.

    The source holds every label id of every message, so each one must be switched on.
    """
    check_label(account)
    messages = thread.get("messages") if isinstance(thread, Mapping) else None
    if not isinstance(messages, list) or not messages:
        raise GoogleApiError("Gmail returned a thread with no messages.")
    labels: set[str] = set()
    texts: list[str] = []
    for message in messages:
        labels |= _label_ids(message)
        texts.append(_message_text(message))
    source = MailSource(account, frozenset(labels))
    return Content("\n\n---\n\n".join(texts), source, _mint=_CONTENT_MINT)


def message_headers(message: Mapping[str, object]) -> dict[str, str]:
    """The kept headers of a message resource by name, for a listing. Text, never a source."""
    payload = message.get("payload")
    return dict(_headers(payload if isinstance(payload, Mapping) else {}))


def _label_ids(message: object) -> frozenset[str]:
    """The message's `labelIds` exactly as the API returned them. Missing means no label."""
    if not isinstance(message, Mapping):
        raise GoogleApiError("Gmail returned a message that is not an object.")
    raw = message.get("labelIds", [])
    if not isinstance(raw, list):
        raise GoogleApiError("Gmail returned label ids that are not a list.")
    try:
        return frozenset(check_folder(label) for label in raw)
    except ValueError:
        raise GoogleApiError("Gmail returned a label id that is not plain text.") from None


def _message_text(message: Mapping[str, object]) -> str:
    """The kept headers, then the plain text body, or the snippet if there is none."""
    payload = message.get("payload")
    payload = payload if isinstance(payload, Mapping) else {}
    lines = [f"{name}: {value}" for name, value in _headers(payload)]
    body = "\n".join(_plain_parts(payload))
    if not body.strip():
        snippet = message.get("snippet")
        body = snippet if isinstance(snippet, str) else ""
    return "\n".join(lines) + "\n\n" + body if lines else body


def _headers(payload: Mapping[str, object]) -> list[tuple[str, str]]:
    raw = payload.get("headers")
    found: dict[str, str] = {}
    for header in raw if isinstance(raw, list) else []:
        if not isinstance(header, Mapping):
            continue
        name, value = header.get("name"), header.get("value")
        if isinstance(name, str) and isinstance(value, str):
            for kept in TEXT_HEADERS:
                if name.lower() == kept.lower() and kept not in found:
                    found[kept] = value
    return [(name, found[name]) for name in TEXT_HEADERS if name in found]


def _plain_parts(payload: Mapping[str, object]) -> list[str]:
    """Every `text/plain` part, depth first, decoded from base64url as UTF-8."""
    texts: list[str] = []
    stack: list[object] = [payload]
    seen = 0
    while stack:
        part = stack.pop()
        seen += 1
        if seen > MAX_PARTS:
            raise GoogleApiError("Gmail returned a message with too many parts.")
        if not isinstance(part, Mapping):
            continue
        children = part.get("parts")
        if isinstance(children, list):
            stack.extend(reversed(children))
        if part.get("mimeType") != "text/plain":
            continue
        body = part.get("body")
        data = body.get("data") if isinstance(body, Mapping) else None
        if isinstance(data, str):
            texts.append(_decode(data))
    return texts


def _decode(data: str) -> str:
    try:
        raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except binascii.Error, ValueError:
        raise GoogleApiError("Gmail returned a message body that is not base64url.") from None
    return raw.decode("utf-8", errors="replace")
