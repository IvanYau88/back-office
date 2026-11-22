"""Test doubles for Gmail sign-in: a fake Google, a fake browser, and known secret values."""

import http.client
import io
import json
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from back_office.config import GmailConfig
from back_office.gmail.http import HttpResponse
from back_office.gmail.policy import GMAIL_READONLY_SCOPE, LABELS_URL, PROFILE_URL, TOKEN_URL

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
        if method == "GET" and url == PROFILE_URL:
            return self.profile_by_token.get(auth.removeprefix("Bearer "), self.profile_reply)
        if method == "GET" and url == LABELS_URL:
            return self.labels_by_token.get(auth.removeprefix("Bearer "), self.labels_reply)
        return 404, {"error": "not_found"}


def two_accounts(google: FakeGoogle) -> FakeGoogle:
    """Teach the fake Google a second account, `work`, with its own tokens and address."""
    google.refresh_by_token[WORK_REFRESH_TOKEN] = refresh_ok(WORK_ACCESS_TOKEN)
    google.profile_by_token[WORK_ACCESS_TOKEN] = profile_ok(WORK_EMAIL)
    return google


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
