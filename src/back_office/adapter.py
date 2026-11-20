"""The only module that talks to Ollama.

`ModelAdapter` is the interface the rest of the code depends on.
`OllamaAdapter` implements it over Ollama's `/api/chat` endpoint using the standard library.
"""

import http.client
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

from back_office.config import ModelConfig

type Message = dict[str, Any]


class AdapterError(Exception):
    """The model backend could not produce a usable response."""


class ContextOverflowError(AdapterError):
    """The prompt does not fit in the model context window, and Ollama refused it."""


_CONTEXT_OVERFLOW_MARKER = "exceeds the available context size"


@dataclass(frozen=True)
class ToolSpec:
    """A tool as the model sees it."""

    name: str
    description: str
    parameters: Mapping[str, Any]


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: Any  # JSON as sent by the model; validated against the tool schema later


@dataclass(frozen=True)
class ChatResult:
    content: str
    tool_calls: tuple[ToolCall, ...]
    thinking: str
    prompt_tokens: int
    completion_tokens: int
    duration_ms: float
    model: str

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class ModelAdapter(Protocol):
    @property
    def model(self) -> str: ...

    def chat(self, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> ChatResult: ...


type Transport = Callable[[str, dict[str, Any]], dict[str, Any]]
"""Posts a JSON body to a path and returns the decoded JSON response. Swappable in tests."""


class OllamaAdapter:
    def __init__(self, config: ModelConfig, transport: Transport | None = None) -> None:
        self._config = config
        self._transport = transport or self._http_post

    @property
    def model(self) -> str:
        return self._config.name

    def chat(self, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> ChatResult:
        body: dict[str, Any] = {
            "model": self._config.name,
            "messages": list(messages),
            "stream": False,
            "think": self._config.think,
            "truncate": False,
            "options": {
                "num_ctx": self._config.num_ctx,
                "temperature": self._config.temperature,
            },
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": dict(t.parameters),
                    },
                }
                for t in tools
            ]
        started = time.perf_counter()
        response = self._transport("/api/chat", body)
        duration_ms = (time.perf_counter() - started) * 1000
        return self._parse(response, duration_ms)

    def _parse(self, response: dict[str, Any], duration_ms: float) -> ChatResult:
        if "error" in response:
            error = str(response["error"])
            if _CONTEXT_OVERFLOW_MARKER in error:
                raise ContextOverflowError(f"Ollama refused the prompt: {error}")
            raise AdapterError(f"Ollama returned an error: {error}")
        message = response.get("message")
        if not isinstance(message, dict):
            raise AdapterError("Ollama response has no message")
        calls: list[ToolCall] = []
        for raw in message.get("tool_calls") or []:
            function = raw.get("function") if isinstance(raw, dict) else None
            if not isinstance(function, dict) or not isinstance(function.get("name"), str):
                raise AdapterError(f"malformed tool call from Ollama: {raw!r}")
            calls.append(ToolCall(name=function["name"], arguments=function.get("arguments", {})))
        return ChatResult(
            content=message.get("content") or "",
            tool_calls=tuple(calls),
            thinking=message.get("thinking") or "",
            prompt_tokens=int(response.get("prompt_eval_count") or 0),
            completion_tokens=int(response.get("eval_count") or 0),
            duration_ms=duration_ms,
            model=self._config.name,
        )

    def _http_post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        parts = urlsplit(self._config.base_url)
        host = parts.hostname or ""
        connection = http.client.HTTPConnection(
            host, parts.port or 80, timeout=self._config.connect_timeout_s
        )
        try:
            try:
                connection.connect()
                if connection.sock is not None:
                    connection.sock.settimeout(self._config.request_timeout_s)
                payload = json.dumps(body).encode("utf-8")
                connection.request(
                    "POST", path, body=payload, headers={"Content-Type": "application/json"}
                )
                response = connection.getresponse()
                data = response.read()
            except TimeoutError as exc:
                raise AdapterError(f"timed out talking to Ollama at {parts.netloc}") from exc
            except OSError as exc:
                raise AdapterError(f"cannot reach Ollama at {parts.netloc}: {exc}") from exc
            except http.client.HTTPException as exc:
                raise AdapterError(f"HTTP error talking to Ollama: {exc}") from exc
        finally:
            connection.close()
        try:
            decoded = json.loads(data)
        except json.JSONDecodeError as exc:
            raise AdapterError(f"Ollama returned non-JSON (status {response.status})") from exc
        if not isinstance(decoded, dict):
            raise AdapterError("Ollama returned an unexpected JSON shape")
        if response.status != 200 and "error" not in decoded:
            raise AdapterError(f"Ollama returned HTTP {response.status}")
        return decoded
