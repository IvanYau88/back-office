"""PKCE, the consent URL, and the loopback receiver."""

import base64
import hashlib
import http.client
import threading
from urllib.parse import parse_qs, urlsplit

import pytest

from back_office.gmail.errors import LoginError
from back_office.gmail.oauth import LoopbackReceiver, Pkce, consent_url
from back_office.gmail.policy import AUTH_URL, GMAIL_READONLY_SCOPE


def test_pkce_challenge_is_the_s256_of_the_verifier() -> None:
    pkce = Pkce.new()
    verifier = pkce.verifier.reveal()
    assert 43 <= len(verifier) <= 128
    digest = hashlib.sha256(verifier.encode()).digest()
    assert pkce.challenge == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    assert Pkce.new().verifier != pkce.verifier


def test_consent_url_asks_for_only_the_readonly_scope() -> None:
    pkce = Pkce.new()
    url = consent_url("cid", "http://127.0.0.1:5000/", "st", pkce)
    assert url.startswith(AUTH_URL + "?")
    query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    assert query == {
        "client_id": "cid",
        "redirect_uri": "http://127.0.0.1:5000/",
        "response_type": "code",
        "scope": GMAIL_READONLY_SCOPE,
        "state": "st",
        "code_challenge": pkce.challenge,
        "code_challenge_method": "S256",
        "prompt": "consent",
    }
    assert pkce.verifier.reveal() not in url


def get(receiver: LoopbackReceiver, path: str) -> tuple[int, str]:
    port = urlsplit(receiver.redirect_uri).port
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read().decode()
    finally:
        connection.close()


def test_receiver_listens_only_on_loopback() -> None:
    with LoopbackReceiver() as receiver:
        assert receiver.redirect_uri.startswith("http://127.0.0.1:")
        assert receiver._server.server_address[0] == "127.0.0.1"


def test_receiver_returns_the_code_and_logs_nothing(capfd: pytest.CaptureFixture[str]) -> None:
    with LoopbackReceiver() as receiver:
        seen: list[tuple[int, str]] = []
        visit = threading.Thread(
            target=lambda: seen.extend(
                [get(receiver, "/?state=wrong&code=x"), get(receiver, "/?state=s&code=c0de")]
            )
        )
        visit.start()
        code = receiver.wait_for_code("s", 5)
        visit.join()
    assert code.reveal() == "c0de"
    assert [status for status, _ in seen] == [404, 200]
    captured = capfd.readouterr()
    assert captured.out == ""
    assert captured.err == ""  # the request line holds the code, so it is never logged


def test_receiver_answers_404_to_a_state_that_is_not_ascii(
    capfd: pytest.CaptureFixture[str],
) -> None:
    with LoopbackReceiver() as receiver:
        seen: list[tuple[int, str]] = []
        visit = threading.Thread(
            target=lambda: seen.extend(
                [get(receiver, "/?state=%C3%A9&code=x"), get(receiver, "/?state=s&code=c0de")]
            )
        )
        visit.start()
        code = receiver.wait_for_code("s", 5)
        visit.join()
    assert code.reveal() == "c0de"
    assert [status for status, _ in seen] == [404, 200]
    assert capfd.readouterr().err == ""


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("state=s&error=access_denied", "you declined access"),
        ("state=s&error=server_error", "Google sent an error"),
        ("state=s", "no authorization code"),
    ],
)
def test_receiver_reports_a_failed_redirect(query: str, message: str) -> None:
    with LoopbackReceiver() as receiver:
        visit = threading.Thread(target=lambda: get(receiver, f"/?{query}"))
        visit.start()
        with pytest.raises(LoginError, match=message):
            receiver.wait_for_code("s", 5)
        visit.join()
