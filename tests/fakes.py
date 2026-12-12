"""Test doubles: config, scripted replies, and a fake Ollama below the adapter."""

import http.client
import io
import json
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from hugo.adapter import ChatResult, Message, ToolCall, ToolSpec
from hugo.config import AppConfig, Limits, ModelConfig, PathsConfig


def make_config(tmp_path: Path, *, max_retries: int = 2) -> AppConfig:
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
        limits=Limits(max_retries=max_retries),
        paths=PathsConfig(data_dir=tmp_path / "data", skills_dir=tmp_path / "skills"),
    )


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
    name="fake-local-model",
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
    Ollama, and anything else gets the real class, so integration tests still reach a real
    server."""
    handler = FAKE_OLLAMA_PORTS.get(port or 80)
    if host == "127.0.0.1" and handler is not None:
        return _FakeOllamaConnection(handler)
    return _REAL_HTTP_CONNECTION(host, port, **kwargs)
