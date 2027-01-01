import http.client
from collections.abc import Iterator
from pathlib import Path

import pytest
from curl_cffi import requests as curl_requests

from hugo.careerops import client
from hugo.config import AppConfig
from tests.fakes import FAKE_PORTS, http_connection, make_config


@pytest.fixture
def config(tmp_path: Path) -> AppConfig:
    return make_config(tmp_path)


@pytest.fixture(autouse=True)
def fake_ollama_http(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fakes registered with `tests.fakes.fake_port` answer the model client's own HTTP code,
    so nothing above `http.client` is replaced in tests."""
    monkeypatch.setattr(http.client, "HTTPConnection", http_connection)
    yield
    FAKE_PORTS.clear()


class _NoRealHTTPS:
    """Unit tests stay offline: a real HTTPS connection fails the test that opens it."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        raise AssertionError("a unit test tried to open a real HTTPS connection")


@pytest.fixture(autouse=True)
def no_real_https(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http.client, "HTTPSConnection", _NoRealHTTPS)


@pytest.fixture(autouse=True)
def no_real_claude(monkeypatch: pytest.MonkeyPatch) -> None:
    """No unit test reaches the owner's Claude chat: `hugo.careerops.client` starts nothing."""

    def refuse(*args: object, **kwargs: object) -> str:
        raise AssertionError("a unit test tried to start Claude Code")

    monkeypatch.setattr(client, "_run", refuse)


class _NoRealFetch:
    """Unit tests stay offline: curl_cffi, which yfinance and `hugo.money.net` use, never
    sends. A test that needs answers replaces `Session.request` with a fake below the guard."""

    def __call__(self, *args: object, **kwargs: object) -> object:
        raise AssertionError("a unit test tried to fetch from the network")


@pytest.fixture(autouse=True)
def no_real_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(curl_requests.Session, "request", _NoRealFetch())
