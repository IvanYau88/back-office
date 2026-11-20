"""Google's installed-app OAuth flow with PKCE and a loopback redirect on 127.0.0.1.

See https://developers.google.com/identity/protocols/oauth2/native-app for the protocol.
"""

import base64
import hashlib
import secrets
import socketserver
import time
from collections.abc import Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlencode, urlsplit

from back_office.gmail.errors import GoogleApiError, LoginError, TokenRevokedError
from back_office.gmail.http import GoogleHttp, JsonResponse
from back_office.gmail.policy import (
    AUTH_URL,
    GMAIL_READONLY_SCOPE,
    TOKEN_URL,
    require_readonly_scope,
)
from back_office.gmail.secret import Secret
from back_office.gmail.storage import ClientInfo

LOOPBACK_HOST = "127.0.0.1"

# Google error codes that mean the stored sign-in is no longer usable.
_CLIENT_HINT = (
    " Check that the client file is the Desktop app client downloaded from Google Cloud"
    " and that the client was not deleted."
)
_SIGN_IN_GONE = frozenset({"invalid_grant", "unauthorized_client", "invalid_client"})


@dataclass(frozen=True)
class Pkce:
    verifier: Secret
    challenge: str  # the S256 hash of the verifier; public by design

    @classmethod
    def new(cls) -> Pkce:
        verifier = secrets.token_urlsafe(64)  # 86 characters, within RFC 7636's 43 to 128
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        return cls(Secret(verifier), challenge)


def consent_url(
    client_id: str, redirect_uri: str, state: str, pkce: Pkce, login_hint: str | None = None
) -> str:
    """The page the captain opens in a browser. It holds nothing secret.

    `login_hint` preselects the Google account when an existing label is signed in again.
    """
    query = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": GMAIL_READONLY_SCOPE,
        "state": state,
        "code_challenge": pkce.challenge,
        "code_challenge_method": "S256",
        "prompt": "consent",  # always return a fresh refresh token
    }
    if login_hint:
        query["login_hint"] = login_hint
    return f"{AUTH_URL}?{urlencode(query)}"


@dataclass(frozen=True)
class Grant:
    refresh_token: Secret
    access_token: Secret
    scopes: frozenset[str]


@dataclass(frozen=True)
class AccessToken:
    """A short-lived access token. Construction fails unless the scope is exactly read-only."""

    value: Secret
    scopes: frozenset[str]

    def __post_init__(self) -> None:
        require_readonly_scope(self.scopes)


def exchange_code(
    http: GoogleHttp, client: ClientInfo, code: Secret, pkce: Pkce, redirect_uri: str
) -> Grant:
    response = http.post_form(
        TOKEN_URL,
        {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": pkce.verifier,
            "client_id": client.client_id,
            "client_secret": client.client_secret,
            "redirect_uri": redirect_uri,
        },
    )
    if not response.ok:
        error = _error_code(response)
        hint = _CLIENT_HINT if error in {"invalid_client", "unauthorized_client"} else ""
        raise LoginError(f"Google refused the sign-in code ({error}).{hint}")
    scopes = require_readonly_scope(_scopes(response.data))
    refresh, access = response.data.get("refresh_token"), response.data.get("access_token")
    if not isinstance(refresh, str) or not refresh:
        raise LoginError("Google did not return a refresh token, so nothing was saved.")
    if not isinstance(access, str) or not access:
        raise LoginError("Google did not return an access token, so nothing was saved.")
    return Grant(Secret(refresh), Secret(access), scopes)


def refresh_access_token(
    http: GoogleHttp, client: ClientInfo, refresh_token: Secret
) -> AccessToken:
    response = http.post_form(
        TOKEN_URL,
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client.client_id,
            "client_secret": client.client_secret,
        },
    )
    if not response.ok:
        code = _error_code(response)
        if code in _SIGN_IN_GONE:
            raise TokenRevokedError(
                f"Google no longer accepts your Gmail sign-in ({code}): it expired, was "
                "revoked, or the OAuth client changed."
            )
        raise GoogleApiError(f"Google refused to refresh the sign-in ({code}).")
    access = response.data.get("access_token")
    if not isinstance(access, str) or not access:
        raise GoogleApiError("Google's refresh response had no access token.")
    # Google may omit `scope` on refresh; the stored token's scope was checked at sign-in.
    scopes = _scopes(response.data) or frozenset({GMAIL_READONLY_SCOPE})
    return AccessToken(Secret(access), scopes)


def _scopes(data: Mapping[str, Any]) -> frozenset[str]:
    scope = data.get("scope")
    return frozenset(scope.split()) if isinstance(scope, str) else frozenset()


def _error_code(response: JsonResponse) -> str:
    """Google's short error code, such as invalid_grant. Descriptions are never echoed."""
    error = response.data.get("error")
    if isinstance(error, str) and error.replace("_", "").isalnum() and len(error) <= 64:
        return error
    return f"HTTP {response.status}"


class LoopbackReceiver:
    """Listens once on 127.0.0.1 for Google's redirect and returns the authorization code.

    The port is picked by the OS. Google accepts any port on the loopback address for a
    Desktop app client. Requests are never logged, because the URL carries the code.
    """

    def __init__(self) -> None:
        try:
            self._server = _Server((LOOPBACK_HOST, 0), _Handler)
        except OSError as exc:
            raise LoginError(
                f"Could not listen on {LOOPBACK_HOST} for the sign-in ({type(exc).__name__})."
            ) from None
        port = self._server.server_address[1]
        self.redirect_uri = f"http://{LOOPBACK_HOST}:{port}/"

    def __enter__(self) -> LoopbackReceiver:
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.server_close()

    def wait_for_code(self, state: str, timeout_s: float) -> Secret:
        self._server.expected_state = state
        deadline = time.monotonic() + timeout_s
        while self._server.outcome is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LoginError(f"No sign-in arrived within {timeout_s:g} seconds.")
            self._server.timeout = remaining
            self._server.handle_request()
        outcome = self._server.outcome
        if isinstance(outcome, LoginError):
            raise outcome
        return outcome


class _Server(socketserver.TCPServer):
    # TCPServer, not HTTPServer: HTTPServer looks up the host name, which is a DNS call.
    allow_reuse_address = False
    expected_state = ""
    outcome: Secret | LoginError | None = None


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    timeout = 10  # a connection that sends nothing cannot hold the listener
    _DONE: ClassVar[bytes] = b"Sign-in received. Close this tab and check the terminal.\n"
    _FAILED: ClassVar[bytes] = b"Sign-in did not complete. See the terminal for details.\n"

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path != "/" or not secrets.compare_digest(
            params.get("state", "").encode(), self.server.expected_state.encode()
        ):
            # Not Google's redirect for this sign-in (a favicon, a stale tab): keep waiting.
            self._reply(404, b"Not found.\n")
            return
        error, code = params.get("error"), params.get("code")
        if error:
            reason = "you declined access" if error == "access_denied" else "Google sent an error"
            self.server.outcome = LoginError(f"Sign-in did not complete: {reason}.")
            self._reply(400, self._FAILED)
        elif code:
            self.server.outcome = Secret(code)
            self._reply(200, self._DONE)
        else:
            self.server.outcome = LoginError("Google's redirect had no authorization code.")
            self._reply(400, self._FAILED)

    def _reply(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        """Silenced: the default writes the request line, which holds the code, to stderr."""
