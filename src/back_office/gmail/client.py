"""A read-only Gmail API client. It exists only with a gmail.readonly access token."""

import re
from dataclasses import dataclass
from typing import TypeGuard

from back_office.gmail.errors import (
    AccountMismatchError,
    GoogleApiError,
    SignInRequiredError,
    TokenRevokedError,
)
from back_office.gmail.http import GoogleHttp, JsonResponse
from back_office.gmail.oauth import AccessToken, refresh_access_token
from back_office.gmail.policy import PROFILE_URL, require_readonly_scope
from back_office.gmail.storage import ClientInfo, StoredToken

_EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s]{1,255}")


@dataclass(frozen=True)
class Profile:
    email: str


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
        response = self._http.get_json(PROFILE_URL, self._token.value)
        if response.status == 401:
            raise TokenRevokedError("Gmail rejected the access token.")
        if not response.ok:
            raise GoogleApiError(f"Gmail API error: {_api_message(response)}")
        email = response.data.get("emailAddress")
        if not isinstance(email, str) or not _EMAIL.fullmatch(email):
            raise GoogleApiError("Gmail's profile response had no valid email address.")
        return Profile(email)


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
