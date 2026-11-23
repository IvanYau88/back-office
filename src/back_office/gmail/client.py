"""A read-only Gmail API client. It exists only with a gmail.readonly access token."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TypeGuard

from back_office.decide.source import check_folder
from back_office.gmail.errors import (
    AccountMismatchError,
    GoogleApiError,
    NetworkPolicyError,
    SignInRequiredError,
    TokenRevokedError,
)
from back_office.gmail.http import GoogleHttp, JsonResponse
from back_office.gmail.oauth import AccessToken, refresh_access_token
from back_office.gmail.policy import (
    LABELS_URL,
    MESSAGES_URL,
    PROFILE_URL,
    check_message_id,
    message_url,
    require_readonly_scope,
)
from back_office.gmail.storage import ClientInfo, StoredToken

_EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s]{1,255}")


@dataclass(frozen=True)
class Profile:
    email: str


class LabelType(StrEnum):
    SYSTEM = "system"  # made by Gmail, such as INBOX, UNREAD, or CATEGORY_UPDATES
    USER = "user"  # made by the account owner


@dataclass(frozen=True)
class Label:
    """One Gmail label. `id` is what the API puts in a message's `labelIds`; `name` is the
    display name, which the owner can change and which may hold any text."""

    id: str
    name: str
    type: LabelType


UNREAD_QUERY = "is:unread in:inbox"
"""The one search `unread` runs. It is fixed text: no caller and no mail can change it."""
MAX_UNREAD = 50
HEADERS_ONLY = ("From", "To", "Subject", "Date")


@dataclass(frozen=True)
class MessageRef:
    """A message id and its thread id, as `users.messages.list` returns them."""

    id: str
    thread_id: str


@dataclass(frozen=True)
class UnreadPage:
    """Up to the requested number of unread messages, newest first. `more` is true when Gmail
    said there are further unread messages that were not returned."""

    messages: tuple[MessageRef, ...]
    more: bool


class GmailClient:
    """Only GET requests, only with exactly the read-only scope.

    The scope is checked here as well as on `AccessToken`, so no Gmail client built from this
    package can hold a token that could send, delete, move, or edit mail.
    """

    def __init__(self, http: GoogleHttp, token: AccessToken) -> None:
        if not isinstance(token, AccessToken):
            raise TypeError("GmailClient needs an AccessToken")
        require_readonly_scope(token.scopes)
        self._http = http
        self._token = token

    @property
    def scopes(self) -> frozenset[str]:
        """The granted scopes: always exactly gmail.readonly."""
        return self._token.scopes

    def profile(self) -> Profile:
        """`users.getProfile`: the account address. Reads no message."""
        data = self._get(PROFILE_URL)
        email = data.get("emailAddress")
        if not isinstance(email, str) or not _EMAIL.fullmatch(email):
            raise GoogleApiError("Gmail's profile response had no valid email address.")
        return Profile(email)

    def labels(self) -> tuple[Label, ...]:
        """`users.labels.list`: every label's id, name, and type, in the API's order.

        It reads no message and changes nothing. Gmail returns every label in one response.
        """
        raw = self._get(LABELS_URL).get("labels", [])
        if not isinstance(raw, list):
            raise GoogleApiError("Gmail's label list response had no list of labels.")
        return tuple(_label(item) for item in raw)

    def unread(self, limit: int = 25) -> UnreadPage:
        """`users.messages.list` for unread mail in the inbox: ids only, no message text.

        It changes nothing, so the messages stay unread. At most `limit` (1 to 50) come back.
        """
        if type(limit) is not int or not 1 <= limit <= MAX_UNREAD:
            raise ValueError(f"limit must be a whole number from 1 to {MAX_UNREAD}")
        data = self._get(MESSAGES_URL, [("q", UNREAD_QUERY), ("maxResults", str(limit))])
        raw = data.get("messages", [])
        if not isinstance(raw, list):
            raise GoogleApiError("Gmail's message list response had no list of messages.")
        refs = tuple(_ref(item) for item in raw[:limit])
        return UnreadPage(refs, more=len(raw) > limit or bool(data.get("nextPageToken")))

    def message(self, message_id: str, *, headers_only: bool = False) -> dict[str, object]:
        """`users.messages.get`: one message resource, format `full`, or `metadata` with only
        the headers in HEADERS_ONLY. It changes nothing: a read does not mark mail as read.

        The resource is returned as Gmail sent it. Build `Content` from it only with
        `back_office.gmail.content`, which is what binds the mail's source.
        """
        query = [("format", "metadata" if headers_only else "full")]
        if headers_only:
            query += [("metadataHeaders", name) for name in HEADERS_ONLY]
        data = self._get(message_url(message_id), query)
        if data.get("id") != message_id:
            raise GoogleApiError("Gmail returned a different message than the one asked for.")
        return data

    def _get(self, url: str, query: Sequence[tuple[str, str]] = ()) -> dict[str, object]:
        response = self._http.get_json(url, self._token.value, query)
        if response.status == 401:
            raise TokenRevokedError("Gmail rejected the access token.")
        if not response.ok:
            raise GoogleApiError(f"Gmail API error: {_api_message(response)}")
        return response.data


def connect(
    http: GoogleHttp, client: ClientInfo, token: StoredToken
) -> tuple[GmailClient, Profile]:
    """Open one account's mailbox, read-only, and prove it is the mailbox the label names.

    The token is refreshed, then the profile address must match the address recorded at
    sign-in, so a token can never be used for the wrong mailbox without an error.
    """
    try:
        access = refresh_access_token(http, client, token.refresh_token)
        gmail = GmailClient(http, access)
        profile = gmail.profile()
    except SignInRequiredError as exc:
        exc.account = token.account
        raise
    if not same_address(profile.email, token.email):
        raise AccountMismatchError(
            f"This sign-in now opens {profile.email}, but it was made for {token.email}. "
            "It was not used.",
            token.account,
        )
    return gmail, profile


def _label(item: object) -> Label:
    """One label resource, checked. Any other field Gmail sends is ignored."""
    if not isinstance(item, dict):
        raise GoogleApiError("Gmail returned a label that is not an object.")
    try:
        label_id = check_folder(item.get("id"))
    except ValueError:
        raise GoogleApiError("Gmail returned a label id that is not plain text.") from None
    name = item.get("name")
    if not isinstance(name, str):
        raise GoogleApiError("Gmail returned a label with no name.")
    kind = item.get("type")
    if not isinstance(kind, str) or kind not in set(LabelType):
        raise GoogleApiError("Gmail returned a label that is neither system nor user.")
    return Label(label_id, name, LabelType(kind))


def _ref(item: object) -> MessageRef:
    if not isinstance(item, dict):
        raise GoogleApiError("Gmail returned a message reference that is not an object.")
    try:
        message_id = check_message_id(item.get("id"))
    except NetworkPolicyError:
        raise GoogleApiError("Gmail returned a message id that is not plain text.") from None
    thread_id = item.get("threadId")
    if not isinstance(thread_id, str):
        raise GoogleApiError("Gmail returned a message with no thread id.")
    return MessageRef(message_id, thread_id)


def same_address(a: str, b: str) -> bool:
    return a.strip().casefold() == b.strip().casefold()


def _api_message(response: JsonResponse) -> str:
    """Google's machine-readable reason codes only, never free text from the response."""
    error = response.data.get("error")
    reasons: set[str] = set()
    if isinstance(error, dict):
        items = [*_dicts(error.get("errors")), *_dicts(error.get("details"))]
        reasons = {r for item in items if _is_code(r := item.get("reason"))}
        if _is_code(status := error.get("status")):
            reasons.add(status)
    message = f"HTTP {response.status}"
    if reasons:
        message += f" ({', '.join(sorted(reasons))})"
    if reasons & _API_DISABLED:
        message += ". Enable the Gmail API in your Google Cloud project, then run it again"
    return message + "."


_API_DISABLED = frozenset({"SERVICE_DISABLED", "accessNotConfigured"})


def _dicts(value: object) -> list[dict[str, object]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _is_code(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and 0 < len(value) <= 64 and value.replace("_", "").isalnum()
