"""Network boundary: sign-in and status contact only the allow-listed Google hosts.

The real `https_transport` runs here. `HTTPSConnection` is replaced by a recorder that answers
like Google, and every socket connect and DNS lookup is watched, so a request to any other host,
or one that bypassed the transport, fails the test.
"""

import http.client
import io
import json
import socket
import ssl
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from back_office.config import GmailConfig
from back_office.gmail import commands
from back_office.gmail.client import connect
from back_office.gmail.commands import EXIT_OK, Env
from back_office.gmail.http import GoogleHttp, https_transport
from back_office.gmail.policy import ALLOWED_HOSTS, GMAIL_READONLY_SCOPE
from back_office.gmail.secret import Secret
from back_office.gmail.storage import ClientInfo, StoredToken
from back_office.logs import MemoryLogger
from tests.fakes import make_gmail_config
from tests.gmail_fakes import (
    ACCOUNT,
    CLIENT_ID,
    CLIENT_SECRET,
    EMAIL,
    NOW,
    REFRESH_TOKEN,
    BrowserTerminal,
    FakeGoogle,
    message_resource,
    write_client,
    write_token,
)

LOOPBACK = "127.0.0.1"


class Recorder:
    def __init__(self) -> None:
        self.google = FakeGoogle()
        self.https: list[tuple[str, int | None, str, str]] = []
        self.contexts: list[ssl.SSLContext] = []
        self.sockets: list[Any] = []
        self.lookups: list[Any] = []


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    recorder = Recorder()

    class FakeResponse:
        def __init__(self, status: int, body: bytes) -> None:
            self.status = status
            self._body = io.BytesIO(body)

        def read(self, amount: int | None = None) -> bytes:
            return self._body.read(amount)

    class RecordingHTTPSConnection:
        def __init__(
            self, host: str, port: int | None = None, *, timeout: float, context: ssl.SSLContext
        ) -> None:
            self.host, self.port = host, port
            recorder.contexts.append(context)

        def request(
            self, method: str, path: str, body: bytes | None, headers: dict[str, str]
        ) -> None:
            recorder.https.append((self.host, self.port, method, path))
            url = f"https://{self.host}{path}"
            self._response = recorder.google(method, url, headers, body)

        def getresponse(self) -> FakeResponse:
            return FakeResponse(self._response.status, self._response.body)

        def close(self) -> None:
            pass

    real_connect = socket.socket.connect
    real_getaddrinfo = socket.getaddrinfo

    def watched_connect(self: socket.socket, address: Any) -> None:
        recorder.sockets.append(address)
        if address[0] != LOOPBACK:
            raise AssertionError(f"unexpected connection to {address!r}")
        real_connect(self, address)

    def watched_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        recorder.lookups.append(host)
        if host != LOOPBACK:
            raise AssertionError(f"unexpected DNS lookup of {host!r}")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(http.client, "HTTPSConnection", RecordingHTTPSConnection)
    monkeypatch.setattr(socket.socket, "connect", watched_connect)
    monkeypatch.setattr(socket, "getaddrinfo", watched_getaddrinfo)
    return recorder


def env_for(out: io.StringIO) -> Env:
    # transport=None: the commands build the real standard-library HTTPS transport.
    return Env(logger=MemoryLogger(), out=out, err=io.StringIO(), clock=lambda: NOW)


def test_login_status_and_labels_contact_only_allowed_hosts(
    tmp_path: Path, recorder: Recorder
) -> None:
    gmail: GmailConfig = make_gmail_config(tmp_path)
    write_client(gmail)
    browser = BrowserTerminal()

    assert commands.login(gmail, ACCOUNT, env_for(browser)) == EXIT_OK
    browser.join()
    assert commands.status(gmail, env_for(io.StringIO())) == EXIT_OK
    assert commands.labels(gmail, ACCOUNT, env_for(io.StringIO())) == EXIT_OK

    assert recorder.https == [
        ("oauth2.googleapis.com", None, "POST", "/token"),
        ("gmail.googleapis.com", None, "GET", "/gmail/v1/users/me/profile"),
        ("oauth2.googleapis.com", None, "POST", "/token"),
        ("gmail.googleapis.com", None, "GET", "/gmail/v1/users/me/profile"),
        ("oauth2.googleapis.com", None, "POST", "/token"),
        ("gmail.googleapis.com", None, "GET", "/gmail/v1/users/me/profile"),
        ("gmail.googleapis.com", None, "GET", "/gmail/v1/users/me/labels"),
    ]
    assert {host for host, *_ in recorder.https} <= ALLOWED_HOSTS
    # The only real sockets were the simulated browser reaching the loopback redirect.
    assert recorder.sockets
    assert {address[0] for address in recorder.sockets} == {LOOPBACK}
    assert set(recorder.lookups) <= {LOOPBACK}
    # TLS verifies certificates and host names.
    for context in recorder.contexts:
        assert context.verify_mode is ssl.CERT_REQUIRED
        assert context.check_hostname


def test_the_client_file_cannot_redirect_the_token_request(
    tmp_path: Path, recorder: Recorder
) -> None:
    gmail = make_gmail_config(tmp_path)
    client = json.loads(write_client(gmail).read_text())
    assert client["installed"]["token_uri"].startswith("https://evil.example")
    write_token(gmail, issued_at=NOW - timedelta(days=1))
    assert commands.status(gmail, env_for(io.StringIO())) == EXIT_OK
    assert {host for host, *_ in recorder.https} == ALLOWED_HOSTS


def test_message_reads_use_the_real_transport_with_only_allowed_hosts_and_get(
    recorder: Recorder,
) -> None:

    recorder.google.add_messages(message_resource("m1"))
    token = StoredToken(
        ACCOUNT, EMAIL, Secret(REFRESH_TOKEN), frozenset({GMAIL_READONLY_SCOPE}), NOW
    )
    client = ClientInfo(CLIENT_ID, Secret(CLIENT_SECRET))
    gmail, _ = connect(GoogleHttp(https_transport(1.0), lambda *args: None), client, token)
    gmail.unread(3)
    gmail.message("m1")

    assert recorder.https == [
        ("oauth2.googleapis.com", None, "POST", "/token"),
        ("gmail.googleapis.com", None, "GET", "/gmail/v1/users/me/profile"),
        (
            "gmail.googleapis.com",
            None,
            "GET",
            "/gmail/v1/users/me/messages?q=is%3Aunread+in%3Ainbox&maxResults=3",
        ),
        ("gmail.googleapis.com", None, "GET", "/gmail/v1/users/me/messages/m1?format=full"),
    ]
    assert recorder.sockets == []
    assert recorder.lookups == []
