"""Test doubles: a scripted model adapter and helpers to build config and replies."""

import http.client
import io
import json
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from back_office.adapter import (
    AdapterError,
    ChatResult,
    LoadedModel,
    Message,
    ModelInfo,
    ToolCall,
    ToolSpec,
)
from back_office.config import (
    AppConfig,
    GmailAppMode,
    GmailConfig,
    Limits,
    ModelConfig,
    PathsConfig,
    ReadTextFileConfig,
)

DEFAULT_LIMITS = Limits(
    max_steps=8,
    token_budget=10_000,
    max_retries=2,
    max_repeated_calls=1,
)


def make_config(
    tmp_path: Path, *, limits: Limits = DEFAULT_LIMITS, root: Path | None = None
) -> AppConfig:
    docs = root or tmp_path / "docs"
    docs.mkdir(exist_ok=True)
    return AppConfig(
        model=ModelConfig(
            name="fake-model",
            base_url="http://127.0.0.1:11434",
            num_ctx=4096,
            temperature=0.0,
            think=False,
            connect_timeout_s=1.0,
            request_timeout_s=1.0,
        ),
        limits=limits,
        paths=PathsConfig(state_dir=tmp_path / "state", log_path=tmp_path / "logs" / "steps.jsonl"),
        read_text_file=ReadTextFileConfig(root=docs, max_file_bytes=10_000, max_return_bytes=2_000),
        gmail=make_gmail_config(tmp_path),
    )


def make_gmail_config(tmp_path: Path, *, mode: GmailAppMode = GmailAppMode.TESTING) -> GmailConfig:
    return GmailConfig(secrets_dir=tmp_path / "secrets", app_mode=mode)


def reply(
    content: str = "",
    calls: Sequence[tuple[str, Any]] = (),
    *,
    tokens: int = 10,
) -> ChatResult:
    return ChatResult(
        content=content,
        tool_calls=tuple(ToolCall(name, args) for name, args in calls),
        thinking="",
        prompt_tokens=tokens,
        completion_tokens=0,
        duration_ms=1.0,
        model="fake-model",
    )


def final_answer(summary: str, source: str, quote: str, details: str = "Details.") -> ChatResult:
    body = {
        "summary": summary,
        "details": details,
        "evidence": [{"source": source, "quote": quote}],
    }
    return reply(json.dumps(body))


class ScriptedAdapter:
    """Replays a fixed list of replies and records every request it receives."""

    model = "fake-model"

    def __init__(self, replies: Sequence[ChatResult | Exception]) -> None:
        self._replies = list(replies)
        self.requests: list[tuple[list[Message], tuple[str, ...]]] = []

    def chat(self, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> ChatResult:
        self.requests.append(([dict(m) for m in messages], tuple(t.name for t in tools)))
        if not self._replies:
            raise AssertionError("the model was called more often than the test scripted")
        item = self._replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeHost:
    """An eval host: answers chat with `respond` and fakes Ollama's model management."""

    def __init__(
        self,
        name: str,
        respond: Callable[[list[Message], tuple[str, ...]], ChatResult | Exception],
        *,
        capabilities: tuple[str, ...] = ("completion", "tools", "thinking"),
        loaded: Sequence[LoadedModel] = (),
        reachable: bool = True,
    ) -> None:
        self.model = name
        self._respond = respond
        self.capabilities = capabilities
        self.resident: list[LoadedModel] = list(loaded)
        self.reachable = reachable
        self.unloaded: list[str] = []
        self.chats = 0

    def chat(self, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> ChatResult:
        self.chats += 1
        item = self._respond([dict(m) for m in messages], tuple(t.name for t in tools))
        if isinstance(item, Exception):
            raise item
        if not any(m.name == self.model for m in self.resident):
            self.resident.append(LoadedModel(self.model, 1_000, 1_000))
        return item

    def server_version(self) -> str:
        if not self.reachable:
            raise AdapterError("cannot reach Ollama")
        return "0.0.test"

    def describe(self) -> ModelInfo:
        return ModelInfo(
            name=self.model,
            family="fake",
            parameter_size="1B",
            quantization="Q4_K_M",
            license="Apache License Version 2.0",
            capabilities=self.capabilities,
            disk_bytes=900,
        )

    def loaded(self) -> tuple[LoadedModel, ...]:
        return tuple(self.resident)

    def unload(self, name: str | None = None) -> None:
        target = name or self.model
        self.unloaded.append(target)
        self.resident = [m for m in self.resident if m.name != target]


# ---- a fake Ollama below the adapter, at http.client --------------------------------------------

type OllamaHandler = Callable[[str, str, dict[str, Any] | None], dict[str, Any]]
"""Answers (method, path, JSON body or None) the way Ollama would, with a decoded JSON reply."""

FAKE_OLLAMA_PORTS: dict[int, OllamaHandler] = {}
"""Loopback ports a fake Ollama answers on in this test. `conftest.py` routes
`http.client.HTTPConnection` to `127.0.0.1:<port>` here and clears this after each test."""

_ports = iter(range(40_000, 60_000))
_REAL_HTTP_CONNECTION = http.client.HTTPConnection


def fake_ollama_port(handler: OllamaHandler) -> int:
    """A loopback port no other fake uses, answered by `handler` for the rest of this test."""
    port = next(_ports)
    FAKE_OLLAMA_PORTS[port] = handler
    return port


MODEL = ModelConfig(
    name="fake-summarizer",
    base_url="http://127.0.0.1:11434",
    num_ctx=4096,
    temperature=0.0,
    think=False,
    connect_timeout_s=1.0,
    request_timeout_s=1.0,
)


def fake_ollama_config(handler: OllamaHandler, name: str = MODEL.name) -> ModelConfig:
    """A model config named `name` whose loopback `base_url` is answered by `handler`."""
    return replace(MODEL, name=name, base_url=f"http://127.0.0.1:{fake_ollama_port(handler)}")


def chat_reply(content: str) -> dict[str, Any]:
    """An Ollama /api/chat answer whose message is `content`."""
    return {"message": {"role": "assistant", "content": content}, "done": True}


class _FakeOllamaResponse:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = io.BytesIO(body)

    def read(self, amount: int | None = None) -> bytes:
        return self._body.read(amount)


class _FakeOllamaConnection:
    """Just the part of `HTTPConnection` that `adapter.py` `_send` uses. Opens no socket."""

    sock = None

    def __init__(self, handler: OllamaHandler) -> None:
        self._handler = handler
        self._response: _FakeOllamaResponse | None = None

    def connect(self) -> None:
        pass

    def request(
        self, method: str, path: str, body: bytes | None = None, headers: object = None
    ) -> None:
        decoded = None if body is None else json.loads(body)
        answer = self._handler(method, path, decoded)
        self._response = _FakeOllamaResponse(200, json.dumps(answer).encode("utf-8"))

    def getresponse(self) -> _FakeOllamaResponse:
        assert self._response is not None
        return self._response

    def close(self) -> None:
        pass


def http_connection(host: str, port: int | None = None, **kwargs: Any) -> Any:
    """Stands in for `http.client.HTTPConnection`: a registered loopback port gets its fake
    Ollama, and anything else gets the real class, so integration and browser tests still
    reach real servers."""
    handler = FAKE_OLLAMA_PORTS.get(port or 80)
    if host == "127.0.0.1" and handler is not None:
        return _FakeOllamaConnection(handler)
    return _REAL_HTTP_CONNECTION(host, port, **kwargs)
