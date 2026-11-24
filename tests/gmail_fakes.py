"""Test doubles for Gmail sign-in: a fake Google, a fake browser, and known secret values."""

import base64
import http.client
import io
import json
import tempfile
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from back_office.config import GmailConfig
from back_office.gmail.client import FetchedMessage, GmailClient, connect
from back_office.gmail.http import GoogleHttp, HttpResponse
from back_office.gmail.policy import (
    GMAIL_READONLY_SCOPE,
    LABELS_URL,
    MESSAGES_URL,
    PROFILE_URL,
    TOKEN_URL,
)
from back_office.gmail.secret import Secret
from back_office.gmail.storage import ClientInfo, SecretsStore, StoredToken

# Distinctive values, so a leak anywhere is easy to find.
CLIENT_ID = "1234-test.apps.googleusercontent.com"
CLIENT_SECRET = "GOCSPX-client-secret-SENTINEL-c1"
AUTH_CODE = "4/auth-code-SENTINEL-a2"
REFRESH_TOKEN = "1//refresh-token-SENTINEL-r3"
ACCESS_TOKEN = "ya29.access-token-SENTINEL-t4"
FRESH_ACCESS_TOKEN = "ya29.fresh-access-SENTINEL-t5"
WORK_REFRESH_TOKEN = "1//work-refresh-SENTINEL-r6"
WORK_ACCESS_TOKEN = "ya29.work-access-SENTINEL-t7"
SECRETS = (
    CLIENT_SECRET,
    AUTH_CODE,
    REFRESH_TOKEN,
    ACCESS_TOKEN,
    FRESH_ACCESS_TOKEN,
    WORK_REFRESH_TOKEN,
    WORK_ACCESS_TOKEN,
)

ACCOUNT = "personal"
EMAIL = "captain@example.com"
WORK_EMAIL = "captain@work.example"
NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


def client_json(kind: str = "installed") -> str:
    return json.dumps(
        {
            kind: {
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "project_id": "back-office-test",
                "auth_uri": "https://evil.example/auth",  # never trusted
                "token_uri": "https://evil.example/token",  # never trusted
                "redirect_uris": ["http://localhost"],
            }
        }
    )


def client_path(config: GmailConfig) -> Path:
    return config.secrets_dir / "gmail-client.json"


def write_client(config: GmailConfig, text: str | None = None) -> Path:
    config.secrets_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = client_path(config)
    path.write_text(text if text is not None else client_json())
    path.chmod(0o600)
    return path


def token_path(config: GmailConfig, account: str = ACCOUNT) -> Path:
    return config.secrets_dir / f"gmail-token-{account}.json"


def write_token(
    config: GmailConfig,
    *,
    account: str = ACCOUNT,
    email: str = EMAIL,
    issued_at: datetime = NOW,
    scope: str = GMAIL_READONLY_SCOPE,
    refresh_token: str = REFRESH_TOKEN,
) -> Path:
    config.secrets_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    body = {
        "version": 1,
        "account": account,
        "email": email,
        "scope": scope,
        "issued_at": issued_at.isoformat(),
        "refresh_token": refresh_token,
    }
    path = token_path(config, account)
    path.write_text(json.dumps(body))
    path.chmod(0o600)
    return path


def token_ok(scope: str = GMAIL_READONLY_SCOPE) -> tuple[int, dict[str, Any]]:
    return 200, {
        "access_token": ACCESS_TOKEN,
        "refresh_token": REFRESH_TOKEN,
        "expires_in": 3599,
        "scope": scope,
        "token_type": "Bearer",
    }


def refresh_ok(access_token: str = FRESH_ACCESS_TOKEN) -> tuple[int, dict[str, Any]]:
    return 200, {
        "access_token": access_token,
        "expires_in": 3599,
        "scope": GMAIL_READONLY_SCOPE,
        "token_type": "Bearer",
    }


INVALID_GRANT = (400, {"error": "invalid_grant", "error_description": "Token has been expired."})


def profile_ok(email: str = EMAIL) -> tuple[int, dict[str, Any]]:
    return 200, {"emailAddress": email, "messagesTotal": 10, "historyId": "1"}


LABELS = [  # in the API's order, which is not the order gmail-labels prints
    {"id": "Label_7", "name": "Receipts", "type": "user", "labelListVisibility": "labelShow"},
    {"id": "INBOX", "name": "INBOX", "type": "system", "messageListVisibility": "hide"},
    {"id": "CATEGORY_UPDATES", "name": "CATEGORY_UPDATES", "type": "system"},
    {"id": "Label_12", "name": "accounts/2026", "type": "user"},
    {"id": "UNREAD", "name": "UNREAD", "type": "system"},
]


def labels_ok(labels: list[dict[str, Any]] | None = None) -> tuple[int, dict[str, Any]]:
    return 200, {"labels": LABELS if labels is None else labels}


def message_resource(
    message_id: str,
    *,
    subject: str = "Hello",
    sender: str = "Pat <pat@sender.example>",
    body: str = "Hello there.",
    labels: tuple[str, ...] = ("INBOX", "UNREAD"),
) -> dict[str, Any]:
    """A `users.messages.get` resource in format `full`, with one text/plain part."""
    data = base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")
    return {
        "id": message_id,
        "threadId": f"t-{message_id}",
        "labelIds": list(labels),
        "snippet": body[:60],
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "From", "value": sender},
                {"name": "To", "value": EMAIL},
                {"name": "Subject", "value": subject},
                {"name": "Date", "value": "Mon, 9 Mar 2026 09:12:00 +0000"},
                {"name": "X-Secret-Header", "value": "never kept"},
            ],
            "parts": [{"mimeType": "text/plain", "body": {"data": data, "size": len(body)}}],
        },
    }


def unread_ok(*ids: str, more: bool = False) -> tuple[int, dict[str, Any]]:
    """A `users.messages.list` answer. No ids is Gmail's answer for an empty list: no key."""
    data: dict[str, Any] = {"resultSizeEstimate": len(ids)}
    if ids:
        data["messages"] = [{"id": i, "threadId": f"t-{i}"} for i in ids]
    if more:
        data["nextPageToken"] = "page-2"
    return 200, data


def metadata_only(resource: dict[str, Any], names: list[str]) -> dict[str, Any]:
    """What Gmail returns for format `metadata`: the asked-for headers, and no body."""
    wanted = {n.lower() for n in names}
    payload = resource["payload"]
    headers = [h for h in payload["headers"] if h["name"].lower() in wanted]
    return {**resource, "payload": {"mimeType": payload["mimeType"], "headers": headers}}


@dataclass
class Request:
    method: str
    url: str
    headers: dict[str, str]
    form: dict[str, str]


type Reply = tuple[int, dict[str, Any]] | Exception


@dataclass
class FakeGoogle:
    """Answers the token, profile, and label list endpoints, and records every request.

    `refresh_by_token`, `profile_by_token`, and `labels_by_token` give per-account answers,
    keyed by the refresh token sent and the bearer token sent; anything else gets the default.
    """

    code_reply: Reply = field(default_factory=token_ok)
    refresh_reply: Reply = field(default_factory=refresh_ok)
    profile_reply: Reply = field(default_factory=profile_ok)
    labels_reply: Reply = field(default_factory=labels_ok)
    unread_reply: Reply = field(default_factory=unread_ok)
    messages: dict[str, Reply] = field(default_factory=dict)  # message id -> full resource
    refresh_by_token: dict[str, Reply] = field(default_factory=dict)
    profile_by_token: dict[str, Reply] = field(default_factory=dict)
    labels_by_token: dict[str, Reply] = field(default_factory=dict)
    requests: list[Request] = field(default_factory=list)

    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> HttpResponse:
        form = {k: v[0] for k, v in parse_qs((body or b"").decode()).items()}
        self.requests.append(Request(method, url, dict(headers), form))
        reply = self.route(method, url, form, headers.get("Authorization", ""))
        if isinstance(reply, Exception):
            raise reply
        status, data = reply
        return HttpResponse(status, json.dumps(data).encode())

    def route(self, method: str, url: str, form: Mapping[str, str], auth: str) -> Reply:
        if method == "POST" and url == TOKEN_URL:
            grant = form.get("grant_type")
            if grant == "authorization_code":
                return self.code_reply
            if grant == "refresh_token":
                return self.refresh_by_token.get(form.get("refresh_token", ""), self.refresh_reply)
        if method == "GET":
            return self._get(url, auth.removeprefix("Bearer "))
        return 404, {"error": "not_found"}

    def _get(self, url: str, bearer: str) -> Reply:
        path = url.partition("?")[0]
        if path == PROFILE_URL:
            return self.profile_by_token.get(bearer, self.profile_reply)
        if path == LABELS_URL:
            return self.labels_by_token.get(bearer, self.labels_reply)
        if path == MESSAGES_URL:
            return self.unread_reply
        if path.startswith(MESSAGES_URL + "/"):
            return self._message(url)
        return 404, {"error": "not_found"}

    def _message(self, url: str) -> Reply:
        path, _, query = url.partition("?")
        reply = self.messages.get(path.removeprefix(MESSAGES_URL + "/"), (404, {"error": "x"}))
        if isinstance(reply, Exception) or reply[0] != 200:
            return reply
        params = parse_qs(query)
        if params.get("format") == ["metadata"]:
            return 200, metadata_only(reply[1], params.get("metadataHeaders", []))
        return reply

    def add_messages(self, *resources: dict[str, Any]) -> FakeGoogle:
        """Teach the fake these messages: listed as unread in this order, and readable."""
        self.messages.update({r["id"]: (200, r) for r in resources})
        self.unread_reply = unread_ok(*(r["id"] for r in resources))
        return self


def two_accounts(google: FakeGoogle) -> FakeGoogle:
    """Teach the fake Google a second account, `work`, with its own tokens and address."""
    google.refresh_by_token[WORK_REFRESH_TOKEN] = refresh_ok(WORK_ACCESS_TOKEN)
    google.profile_by_token[WORK_ACCESS_TOKEN] = profile_ok(WORK_EMAIL)
    return google


def address_of(account: str) -> str:
    """The address of the mailbox tests keep under `account`. A label that is neither of the
    captain's two gets an address of its own, so no two labels share a mailbox by accident."""
    known = {ACCOUNT: EMAIL, "work": WORK_EMAIL}
    return known.get(account, f"{account}@other.example")


def signed_in(
    account: str = ACCOUNT,
    email: str = EMAIL,
    refresh_token: str = REFRESH_TOKEN,
    *,
    scopes: frozenset[str] = frozenset({GMAIL_READONLY_SCOPE}),
    issued_at: datetime = NOW,
) -> StoredToken:
    """A sign-in for `account`, made the only way one can be: recorded by a secrets store, here
    a throwaway one. It records only what it is told, so `email` need not be the address the
    refresh token opens: `connect` is what proves that."""
    with tempfile.TemporaryDirectory() as directory:
        return SecretsStore(Path(directory)).record_sign_in(
            account, email, Secret(refresh_token), scopes, issued_at
        )


def open_mailbox(
    google: FakeGoogle,
    account: str = ACCOUNT,
    *,
    email: str = EMAIL,
    refresh_token: str = REFRESH_TOKEN,
) -> GmailClient:
    """A client for `account`, opened the only way one can be: by `connect`, which refreshes
    the token and proves the mailbox's address. The two sign-in requests are then forgotten,
    so a test sees only the requests the code under test sends."""
    token = signed_in(account, email, refresh_token)
    client = ClientInfo(CLIENT_ID, Secret(CLIENT_SECRET))
    gmail, _ = connect(GoogleHttp(google, lambda *args: None), client, token)
    google.requests.clear()
    return gmail


def fetched(account: str, resource: dict[str, Any], *, email: str | None = None) -> FetchedMessage:
    """`resource`, fetched through a client opened on `account`: the only way to get mail that
    `back_office.gmail.content` will build into content. The mailbox is the one at
    `address_of(account)`, unless `email` names another, and Google proves it."""
    address = address_of(account) if email is None else email
    google = FakeGoogle(profile_reply=profile_ok(address))
    google.messages[str(resource["id"])] = (200, resource)
    return open_mailbox(google, account, email=address).message(str(resource["id"]))


class BrowserTerminal(io.StringIO):
    """A terminal whose user opens the printed consent URL in a browser.

    When the consent URL is printed, a thread plays Google: it calls the loopback redirect
    with whatever `redirect_query` returns for the consent URL's query parameters.
    """

    def __init__(
        self, redirect_query: Callable[[dict[str, str]], dict[str, str]] | None = None
    ) -> None:
        super().__init__()
        self._redirect_query = redirect_query or (
            lambda q: {"code": AUTH_CODE, "state": q["state"]}
        )
        self.consent_query: dict[str, str] = {}
        self.thread: threading.Thread | None = None
        self.browser_saw: list[tuple[int, str]] = []

    def write(self, text: str) -> int:
        for word in text.split():
            if word.startswith("https://accounts.google.com/") and self.thread is None:
                self.consent_query = {k: v[0] for k, v in parse_qs(urlsplit(word).query).items()}
                self.thread = threading.Thread(target=self._visit, daemon=True)
                self.thread.start()
        return super().write(text)

    def join(self) -> None:
        """Wait until the simulated browser has read every response."""
        assert self.thread is not None, "the consent URL was never printed"
        self.thread.join(timeout=10)

    def _visit(self) -> None:
        redirect = urlsplit(self.consent_query["redirect_uri"])
        query = "&".join(f"{k}={v}" for k, v in self._redirect_query(self.consent_query).items())
        connection = http.client.HTTPConnection(redirect.hostname or "", redirect.port, timeout=5)
        try:
            connection.request("GET", "/favicon.ico")  # browsers ask for this too
            first = connection.getresponse()
            self.browser_saw.append((first.status, first.read().decode()))
        finally:
            connection.close()
        connection = http.client.HTTPConnection(redirect.hostname or "", redirect.port, timeout=5)
        try:
            connection.request("GET", f"{redirect.path}?{query}")
            response = connection.getresponse()
            self.browser_saw.append((response.status, response.read().decode()))
        finally:
            connection.close()
