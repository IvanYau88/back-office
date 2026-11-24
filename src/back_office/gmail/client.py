"""A read-only Gmail API client. It exists only with a gmail.readonly access token."""

import copy
import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TypeGuard

from back_office.decide.source import canonical_address, check_address, check_folder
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
from back_office.gmail.storage import ClientInfo, StoredToken, check_label, same_address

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


_MAILBOX_MINT = object()  # only `connect` holds it, after it has proven the mailbox
_FETCH_MINT = object()  # only `GmailClient.message` holds it


class FetchedMessage:
    """One `users.messages.get` resource, bound to the mailbox it came from.

    Only `GmailClient.message` makes one, from the client's own proven address and its label,
    so the mailbox and the mail can never be paired by a caller. `back_office.gmail.content`
    builds `Content` only from this. It cannot be changed, and `resource` is a fresh copy on
    every read, so no caller can edit the label ids the source is taken from. It holds mail, so
    the repr shows only the account label, and it is deliberately not a dataclass: `asdict`,
    which `LogRecord.to_json` uses, would otherwise copy the mail into a log line.
    """

    __slots__ = ("_account", "_address", "_resource")

    _account: str
    _address: str
    _resource: dict[str, object]

    def __init__(
        self, account: str, address: str, resource: dict[str, object], *, _mint: object = None
    ) -> None:
        if _mint is not _FETCH_MINT:
            raise TypeError("only GmailClient.message can make a FetchedMessage")
        object.__setattr__(self, "_account", check_label(account))
        object.__setattr__(self, "_address", check_address(address))
        object.__setattr__(self, "_resource", copy.deepcopy(resource))

    @property
    def account(self) -> str:
        """The captain's label for the mailbox this message was fetched from. A display name."""
        return self._account

    @property
    def address(self) -> str:
        """The proven address of the mailbox this message was fetched from."""
        return self._address

    @property
    def resource(self) -> dict[str, object]:
        """The resource exactly as Gmail sent it: a copy, so changing it changes nothing here."""
        return copy.deepcopy(self._resource)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("a FetchedMessage cannot be changed")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("a FetchedMessage cannot be changed")

    def __repr__(self) -> str:
        return f"FetchedMessage(account={self._account!r})"

    def __copy__(self) -> FetchedMessage:
        return self  # immutable, so a copy is the same message

    def __deepcopy__(self, memo: dict[int, object]) -> FetchedMessage:
        return self


class GmailClient:
    """One account's mailbox: only GET requests, only with exactly the read-only scope.

    The scope is checked here as well as on `AccessToken`, so no Gmail client built from this
    package can hold a token that could send, delete, move, or edit mail.

    `address` is the address of the mailbox the client opened, as Google's profile endpoint
    returned it for this very token. Only `connect` can build a client, after it has read that
    address, so no caller can name the mailbox. It is what the cloud switch matches. `account`
    is the captain's label for the sign-in: a display name that decides nothing. Neither can be
    changed, and every message the client fetches carries both (`FetchedMessage`).
    """

    __slots__ = ("_account", "_address", "_http", "_token")

    _account: str
    _address: str
    _http: GoogleHttp
    _token: AccessToken

    def __init__(
        self,
        http: GoogleHttp,
        token: AccessToken,
        account: str,
        address: str,
        *,
        _mint: object = None,
    ) -> None:
        if not isinstance(token, AccessToken):
            raise TypeError("GmailClient needs an AccessToken")
        require_readonly_scope(token.scopes)
        if _mint is not _MAILBOX_MINT:
            raise TypeError("only connect() can open a mailbox, because it proves the account")
        object.__setattr__(self, "_account", check_label(account))
        object.__setattr__(self, "_address", check_address(address))
        object.__setattr__(self, "_http", http)
        object.__setattr__(self, "_token", token)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("a GmailClient cannot be changed")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("a GmailClient cannot be changed")

    @property
    def account(self) -> str:
        """The captain's label for the mailbox this client opened. A display name."""
        return self._account

    @property
    def address(self) -> str:
        """The address of the mailbox this client opened, proven by `connect`, in lowercase."""
        return self._address

    @property
    def scopes(self) -> frozenset[str]:
        """The granted scopes: always exactly gmail.readonly."""
        return self._token.scopes

    def profile(self) -> Profile:
        """`users.getProfile`: the account address. Reads no message."""
        return read_profile(self._http, self._token)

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

    def message(self, message_id: str, *, headers_only: bool = False) -> FetchedMessage:
        """`users.messages.get`: one message resource, format `full`, or `metadata` with only
        the headers in HEADERS_ONLY. It changes nothing: a read does not mark mail as read.

        The resource is returned as Gmail sent it, bound to this client's mailbox. Build
        `Content` from it only with `back_office.gmail.content`, which is what binds the mail's
        source.
        """
        query = [("format", "metadata" if headers_only else "full")]
        if headers_only:
            query += [("metadataHeaders", name) for name in HEADERS_ONLY]
        data = self._get(message_url(message_id), query)
        if data.get("id") != message_id:
            raise GoogleApiError("Gmail returned a different message than the one asked for.")
        return FetchedMessage(self._account, self._address, data, _mint=_FETCH_MINT)

    def _get(self, url: str, query: Sequence[tuple[str, str]] = ()) -> dict[str, object]:
        return _get(self._http, self._token, url, query)


def read_profile(http: GoogleHttp, token: AccessToken) -> Profile:
    """`users.getProfile` with `token`: the address of the mailbox it opens. Reads no message.

    It needs no `GmailClient`, so sign-in can learn which mailbox a new token opens before any
    account label is bound to it.
    """
    if not isinstance(token, AccessToken):
        raise TypeError("read_profile needs an AccessToken")
    require_readonly_scope(token.scopes)
    data = _get(http, token, PROFILE_URL)
    email = data.get("emailAddress")
    if not isinstance(email, str) or not _EMAIL.fullmatch(email):
        raise GoogleApiError("Gmail's profile response had no valid email address.")
    return Profile(email)


def _get(
    http: GoogleHttp, token: AccessToken, url: str, query: Sequence[tuple[str, str]] = ()
) -> dict[str, object]:
    response = http.get_json(url, token.value, query)
    if response.status == 401:
        raise TokenRevokedError("Gmail rejected the access token.")
    if not response.ok:
        raise GoogleApiError(f"Gmail API error: {_api_message(response)}")
    return response.data


def connect(
    http: GoogleHttp, client: ClientInfo, token: StoredToken
) -> tuple[GmailClient, Profile]:
    """Open one account's mailbox, read-only, and prove which mailbox it is.

    The token is refreshed, then Google's profile endpoint says which address it opens. That
    address must match the one recorded at sign-in, so a token can never be used for the wrong
    mailbox without an error. Only then is the client built, with the proven address bound to
    it: this is the one place a `GmailClient` and its `address` are made, and the address comes
    from Google's answer, never from the token file or a caller. The cloud switch matches that
    address, so the label on the token, which the captain picks, decides nothing about what may
    be sent.

    The token must be a `StoredToken` from the secrets store, the only place one is made.
    """
    if type(token) is not StoredToken:
        raise TypeError("connect needs a StoredToken from the secrets store")
    try:
        access = refresh_access_token(http, client, token.refresh_token)
        profile = read_profile(http, access)
    except SignInRequiredError as exc:
        exc.account = token.account
        raise
    if not same_address(profile.email, token.email):
        raise AccountMismatchError(
            f"This sign-in now opens {profile.email}, but it was made for {token.email}. "
            "It was not used.",
            token.account,
        )
    try:
        address = canonical_address(profile.email)
    except ValueError:
        raise GoogleApiError("Gmail's profile response had no valid email address.") from None
    return GmailClient(http, access, token.account, address, _mint=_MAILBOX_MINT), profile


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
