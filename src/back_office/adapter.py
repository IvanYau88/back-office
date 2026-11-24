"""The only module that talks to Ollama.

`ModelAdapter` is the interface the rest of the code depends on.
`OllamaAdapter` implements it over Ollama's HTTP API using the standard library.
It also answers the few questions the eval needs about the Ollama host: what a model is,
what is loaded and how much of it sits on the GPU, and how to unload a model.

`LocalModel` is the model for text that must stay on this machine, such as a whole email.
It has no transport seam: it always sends with this module's own HTTP code, to the one
`LoopbackAddress` it checked when it was made, and it cannot be changed afterwards. Code that
needs a model on this machine accepts exactly a `LocalModel`, which can exist only after that
check, instead of inspecting what some other object looks like: `require_local` is that one
check, and the summarizer and the decision layer both use it.
"""

import http.client
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from back_office.config import ConfigError, LoopbackAddress, ModelConfig, loopback_address

type Message = dict[str, Any]


class AdapterError(Exception):
    """The model backend could not produce a usable response."""


class ContextOverflowError(AdapterError):
    """The prompt does not fit in the model context window, and Ollama refused it."""


class AdapterTimeoutError(AdapterError):
    """Ollama did not answer within the configured timeout."""


class MalformedResponseError(AdapterError):
    """Ollama answered, but the model output could not be parsed, for example a broken tool call."""


class ModelNotLocalError(TypeError):
    """A model that is not a `LocalModel` on this machine was refused before anything was sent."""


_CONTEXT_OVERFLOW_MARKER = "exceeds the available context size"

# Ollama answers a /api/chat request with an error when the model wrote a tool call it cannot
# decode. The server is reachable and the model produced something unparseable, so this is
# invalid model output, not a transport failure. The second pair are Go's JSON decoder messages
# that Ollama passes through, for example "invalid character '.' looking for beginning of value".
_TOOL_CALL_PARSE_MARKERS = (
    "error parsing tool call",
    "looking for beginning of value",
    "unexpected end of JSON input",
)


def is_tool_call_parse_error(error: str) -> bool:
    """Whether an Ollama error message says it could not decode the model's tool call."""
    return any(marker in error for marker in _TOOL_CALL_PARSE_MARKERS)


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


@dataclass(frozen=True)
class ModelInfo:
    """What Ollama reports about an installed model."""

    name: str
    family: str
    parameter_size: str
    quantization: str
    license: str  # the first lines of the license text, or "" if Ollama has none
    capabilities: tuple[str, ...]
    disk_bytes: int


@dataclass(frozen=True)
class LoadedModel:
    """A model Ollama holds in memory, from its process listing."""

    name: str
    size_bytes: int  # total memory the loaded model uses
    vram_bytes: int  # the part of it on the GPU

    @property
    def fully_on_gpu(self) -> bool:
        return self.size_bytes > 0 and self.vram_bytes >= self.size_bytes


class ModelAdapter(Protocol):
    @property
    def model(self) -> str: ...

    def chat(self, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> ChatResult: ...


type Transport = Callable[[str, str, dict[str, Any] | None], dict[str, Any]]
"""Sends (method, path, JSON body or None) and returns the decoded JSON response.

Swappable in tests.
"""


class OllamaAdapter:
    def __init__(self, config: ModelConfig, transport: Transport | None = None) -> None:
        self._config = config
        self._transport = transport or self._http

    @property
    def model(self) -> str:
        return self._config.name

    def chat(self, messages: Sequence[Message], tools: Sequence[ToolSpec]) -> ChatResult:
        started = time.perf_counter()
        response = self._transport("POST", "/api/chat", _chat_body(self._config, messages, tools))
        duration_ms = (time.perf_counter() - started) * 1000
        return _parse_chat(response, duration_ms, self._config.name)

    # --- host queries used by the eval ---------------------------------------------------

    def server_version(self) -> str:
        response = self._checked(self._transport("GET", "/api/version", None))
        return str(response.get("version") or "")

    def describe(self) -> ModelInfo:
        """Size, quantization, license, and capabilities of this adapter's model."""
        shown = self._checked(self._transport("POST", "/api/show", {"model": self._config.name}))
        tags = self._checked(self._transport("GET", "/api/tags", None))
        details = shown.get("details") or {}
        disk_bytes = next(
            (
                int(m.get("size") or 0)
                for m in tags.get("models") or []
                if m.get("name") == self._config.name
            ),
            0,
        )
        return ModelInfo(
            name=self._config.name,
            family=str(details.get("family") or ""),
            parameter_size=str(details.get("parameter_size") or ""),
            quantization=str(details.get("quantization_level") or ""),
            license=_license_headline(str(shown.get("license") or "")),
            capabilities=tuple(str(c) for c in shown.get("capabilities") or []),
            disk_bytes=disk_bytes,
        )

    def loaded(self) -> tuple[LoadedModel, ...]:
        """Every model Ollama has in memory right now, with how much of it is on the GPU."""
        response = self._checked(self._transport("GET", "/api/ps", None))
        return tuple(
            LoadedModel(
                name=str(m.get("name") or m.get("model") or ""),
                size_bytes=int(m.get("size") or 0),
                vram_bytes=int(m.get("size_vram") or 0),
            )
            for m in response.get("models") or []
        )

    def unload(self, name: str | None = None) -> None:
        """Ask Ollama to drop a model (this adapter's model by default) from memory now."""
        body = {"model": name or self._config.name, "keep_alive": 0}
        self._checked(self._transport("POST", "/api/generate", body))

    # --- internals -----------------------------------------------------------------------

    def _checked(self, response: dict[str, Any]) -> dict[str, Any]:
        if "error" in response:
            raise AdapterError(f"Ollama returned an error: {response['error']}")
        return response

    def _http(self, method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        return _send(loopback_address(self._config.base_url), self._config, method, path, body)


class LocalModel:
    """A model on this machine, for text that must not leave it, such as a whole email.

    Its own construction checks everything, so one cannot exist unchecked: `config` must be
    exactly a `ModelConfig`, and its `base_url` must be an http loopback URL, which becomes the
    one `LoopbackAddress` this model ever connects to. It has no transport parameter or
    attribute, it always sends with this module's HTTP code, and it cannot be changed.
    """

    __slots__ = ("_address", "_config")

    _address: LoopbackAddress
    _config: ModelConfig

    def __init__(self, config: ModelConfig) -> None:
        if type(config) is not ModelConfig:
            raise ModelNotLocalError("a LocalModel needs exactly a ModelConfig")
        try:
            address = loopback_address(config.base_url)
        except ConfigError:
            raise ModelNotLocalError("a LocalModel's base_url must be on this machine") from None
        object.__setattr__(self, "_config", config)
        object.__setattr__(self, "_address", address)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("a LocalModel cannot be changed")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("a LocalModel cannot be changed")

    def __reduce__(self) -> str | tuple[Any, ...]:
        raise TypeError("a LocalModel cannot be copied")

    def __repr__(self) -> str:
        return f"LocalModel(model={self._config.name!r}, address={self._address!r})"

    @property
    def model(self) -> str:
        return self._config.name

    @property
    def address(self) -> LoopbackAddress:
        """The address every request goes to, checked when this model was made."""
        return self._address

    def chat(self, messages: Sequence[Message]) -> ChatResult:
        """One chat request with no tools, sent to `address` with this module's HTTP code."""
        started = time.perf_counter()
        body = _chat_body(self._config, messages, ())
        response = _send(self._address, self._config, "POST", "/api/chat", body)
        return _parse_chat(response, (time.perf_counter() - started) * 1000, self._config.name)


def require_local(model: object) -> LocalModel:
    """`model` if it is exactly a `LocalModel`, which can exist only on this machine.

    This is the one check for "a model on this machine". It looks at what `model` is, never at
    what it looks like, so a subclass or a look-alike is refused. Callers run it when they are
    built and again before each request, so an object forced in later receives nothing.
    """
    if type(model) is not LocalModel:
        raise ModelNotLocalError("only exactly a LocalModel, on this machine, is accepted")
    return model


def _chat_body(
    config: ModelConfig, messages: Sequence[Message], tools: Sequence[ToolSpec]
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": config.name,
        "messages": list(messages),
        "stream": False,
        "think": config.think,
        "truncate": False,
        "options": {
            "num_ctx": config.num_ctx,
            "temperature": config.temperature,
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
    return body


def _parse_chat(response: dict[str, Any], duration_ms: float, model: str) -> ChatResult:
    if "error" in response:
        error = str(response["error"])
        if _CONTEXT_OVERFLOW_MARKER in error:
            raise ContextOverflowError(f"Ollama refused the prompt: {error}")
        if is_tool_call_parse_error(error):
            raise MalformedResponseError(f"Ollama could not parse the model output: {error}")
        raise AdapterError(f"Ollama returned an error: {error}")
    message = response.get("message")
    if not isinstance(message, dict):
        raise AdapterError("Ollama response has no message")
    calls: list[ToolCall] = []
    for raw in message.get("tool_calls") or []:
        function = raw.get("function") if isinstance(raw, dict) else None
        if not isinstance(function, dict) or not isinstance(function.get("name"), str):
            raise MalformedResponseError(f"malformed tool call from Ollama: {raw!r}")
        calls.append(ToolCall(name=function["name"], arguments=function.get("arguments", {})))
    return ChatResult(
        content=message.get("content") or "",
        tool_calls=tuple(calls),
        thinking=message.get("thinking") or "",
        prompt_tokens=int(response.get("prompt_eval_count") or 0),
        completion_tokens=int(response.get("eval_count") or 0),
        duration_ms=duration_ms,
        model=model,
    )


def _send(
    address: LoopbackAddress,
    config: ModelConfig,
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> dict[str, Any]:
    """Send one request to exactly `address`, the checked one, and decode the JSON answer.

    `http.client` follows no redirect and reads no proxy setting, so the request goes to this
    address and nowhere else, and a redirect comes back as a failed answer.
    """
    where = (
        f"[{address.host}]:{address.port}"
        if ":" in address.host
        else f"{address.host}:{address.port}"
    )
    connection = http.client.HTTPConnection(
        address.host, address.port, timeout=config.connect_timeout_s
    )
    try:
        try:
            connection.connect()
            if connection.sock is not None:
                connection.sock.settimeout(config.request_timeout_s)
            payload = None if body is None else json.dumps(body).encode("utf-8")
            headers = {} if body is None else {"Content-Type": "application/json"}
            connection.request(method, path, body=payload, headers=headers)
            response = connection.getresponse()
            data = response.read()
        except TimeoutError as exc:
            raise AdapterTimeoutError(f"timed out talking to Ollama at {where}") from exc
        except OSError as exc:
            raise AdapterError(f"cannot reach Ollama at {where}: {exc}") from exc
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


def _license_headline(text: str, max_chars: int = 60) -> str:
    """The first two non-blank lines of a license, squashed to one short line."""
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    headline = " ".join(lines[:2])
    return headline if len(headline) <= max_chars else headline[: max_chars - 3] + "..."
