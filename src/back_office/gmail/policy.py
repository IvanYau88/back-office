"""The one place that says which scope Gmail access uses and which hosts may be contacted.

Everything else in `back_office.gmail` checks against these constants, so widening either
one is a visible change to this file.
"""

from collections.abc import Iterable
from urllib.parse import urlsplit

from back_office.gmail.errors import NetworkPolicyError, ScopeError

GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
"""The only OAuth scope back-office ever requests, stores, or uses."""

# The consent page is opened by the captain's browser, never by this code.
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
LABELS_URL = "https://gmail.googleapis.com/gmail/v1/users/me/labels"

ALLOWED_HOSTS = frozenset(urlsplit(url).hostname for url in (TOKEN_URL, PROFILE_URL, LABELS_URL))
"""Hosts this package may connect to: Google's OAuth token endpoint and the Gmail API."""


def check_url(url: str) -> str:
    """Return `url` if this package may send a request to it, else raise NetworkPolicyError."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise NetworkPolicyError("refused a malformed URL") from None
    allowed = (
        parts.scheme == "https"
        and parts.hostname in ALLOWED_HOSTS
        and parts.netloc == parts.hostname
        and port is None
        and not parts.query
        and not parts.fragment
    )
    if not allowed:
        raise NetworkPolicyError(
            f"refused to contact {parts.netloc or url!r}: only HTTPS requests to "
            f"{', '.join(sorted(h for h in ALLOWED_HOSTS if h))} are allowed"
        )
    return url


def require_readonly_scope(granted: Iterable[str]) -> frozenset[str]:
    """Accept exactly the read-only Gmail scope, nothing more and nothing less."""
    scopes = frozenset(granted)
    if scopes != {GMAIL_READONLY_SCOPE}:
        shown = ", ".join(sorted(scopes)) or "no scopes"
        raise ScopeError(
            f"Google granted {shown}, but back-office needs exactly {GMAIL_READONLY_SCOPE}. "
            "Nothing was saved or used."
        )
    return scopes
