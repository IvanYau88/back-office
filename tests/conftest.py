import http.client
from collections.abc import Iterator
from pathlib import Path

import pytest

from back_office.brief import Brief
from back_office.config import AppConfig
from back_office.logs import MemoryLogger
from back_office.runner import build_registry
from back_office.tools.registry import ToolRegistry
from tests.decide_fakes import UNSCRIPTED_CALLS
from tests.fakes import FAKE_OLLAMA_PORTS, http_connection, make_config


@pytest.fixture
def config(tmp_path: Path) -> AppConfig:
    return make_config(tmp_path)


@pytest.fixture
def docs(config: AppConfig) -> Path:
    path = config.read_text_file.root
    (path / "notes.txt").write_text("The launch is on Friday.\nBring the signed contract.\n")
    return path


@pytest.fixture
def registry(config: AppConfig, docs: Path) -> ToolRegistry:
    return build_registry(config)


@pytest.fixture
def logger() -> MemoryLogger:
    return MemoryLogger()


@pytest.fixture
def brief() -> Brief:
    return Brief(
        goal="Summarise notes.txt.",
        ids=("notes.txt",),
        allowed_tools=("read_text_file",),
        done_criteria="A summary with a quote from notes.txt as evidence.",
    )


@pytest.fixture(autouse=True)
def no_unscripted_backend_calls() -> Iterator[None]:
    """A decision fake that is called with no reply scripted records it, and the test fails."""
    UNSCRIPTED_CALLS.clear()
    yield
    assert UNSCRIPTED_CALLS == [], f"unscripted backend calls: {UNSCRIPTED_CALLS}"


@pytest.fixture(autouse=True)
def fake_ollama_http(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fakes registered with `tests.fakes.fake_ollama_port` answer `OllamaAdapter`'s own HTTP
    code, so code that refuses an injected transport (the triage summarizer) runs in tests."""
    monkeypatch.setattr(http.client, "HTTPConnection", http_connection)
    yield
    FAKE_OLLAMA_PORTS.clear()
