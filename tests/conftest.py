import http.client
from collections.abc import Iterator
from pathlib import Path

import pytest

from hugo.config import AppConfig
from tests.fakes import FAKE_OLLAMA_PORTS, http_connection, make_config


@pytest.fixture
def config(tmp_path: Path) -> AppConfig:
    return make_config(tmp_path)


@pytest.fixture(autouse=True)
def fake_ollama_http(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fakes registered with `tests.fakes.fake_ollama_port` answer the model client's own HTTP
    code, so nothing above `http.client` is replaced in tests."""
    monkeypatch.setattr(http.client, "HTTPConnection", http_connection)
    yield
    FAKE_OLLAMA_PORTS.clear()
