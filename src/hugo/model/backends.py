"""The two local model servers Hugo can use, Ollama and llama-server, behind one interface.

Each backend does two things:

- `verify_local()` proves the configured model is a model file on this machine before
  anything is sent to it. A loopback URL is not enough on its own: Ollama can serve cloud
  models (tags ending in `cloud`) that run on Ollama's servers while the API is still at
  127.0.0.1. Those are refused, loudly, as is any model that is not a real file on disk.
- `chat()` sends one request whose answer is constrained by a JSON schema, with thinking on
  or off for that call, and returns the text with its token counts and timings.

A backend is built only from a `ModelConfig`, whose URL was checked to be a loopback address,
and it connects only to that address (`model/http.py`).
"""

import os
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any, Protocol

from hugo.config import Backend, LoopbackAddress, ModelConfig, ThinkingControl, loopback_address
from hugo.model.http import (
    LocalModelError,
    ModelError,
    ModelMissingError,
    ModelTimeoutError,
    ModelUnreachableError,
    send_json,
    server_name,
)

type Message = dict[str, Any]

# A real model file is gigabytes. A cloud model listed by Ollama is a small stub.
MIN_LOCAL_MODEL_BYTES = 100_000_000
_CLOUD_TAG = re.compile(r"(^|[:\-_.])cloud$", re.IGNORECASE)


@dataclass(frozen=True)
class LocalModelInfo:
    """What was proven about the model before use."""

    backend: Backend
    model: str
    size_bytes: int
    detail: str  # quantization and family, or the served file name
    context: int | None  # the server's context window, where it reports one
    supports_thinking: bool | None  # None when the server cannot say


@dataclass(frozen=True)
class RawReply:
    """One answer, before any check. `content` is the model's text, unparsed."""

    content: str
    thinking: str
    prompt_tokens: int
    completion_tokens: int
    prompt_ms: float
    generation_ms: float
    load_ms: float
    wall_ms: float

    @property
    def prompt_tokens_per_s(self) -> float | None:
        return _rate(self.prompt_tokens, self.prompt_ms)

    @property
    def generation_tokens_per_s(self) -> float | None:
        return _rate(self.completion_tokens, self.generation_ms)


class ModelBackend(Protocol):
    @property
    def config(self) -> ModelConfig: ...

    def verify_local(self) -> LocalModelInfo: ...

    def chat(
        self,
        messages: Sequence[Message],
        schema: Mapping[str, Any],
        *,
        think: bool,
        max_tokens: int | None = None,
    ) -> RawReply: ...

    def with_picture(self, message: Message, png: str) -> Message:
        """`message` with a base64 PNG beside its text, as this server takes it."""
        ...


def make_backend(config: ModelConfig) -> ModelBackend:
    """The backend `config` names. Its URL is checked again here, as a loopback address."""
    if type(config) is not ModelConfig:
        raise LocalModelError("a backend needs exactly a ModelConfig")
    address = loopback_address(config.base_url)
    if config.backend is Backend.OLLAMA:
        return OllamaBackend(config, address)
    return LlamaServerBackend(config, address)


class OllamaBackend:
    def __init__(self, config: ModelConfig, address: LoopbackAddress) -> None:
        self._config = config
        self._address = address

    @property
    def config(self) -> ModelConfig:
        return self._config

    def verify_local(self) -> LocalModelInfo:
        name = self._config.name
        if _CLOUD_TAG.search(name.rsplit("/", 1)[-1]):
            raise LocalModelError(f"{name} is an Ollama cloud model, which runs off this machine")
        tags = self._tags()
        listed = [m for m in tags.get("models") or [] if isinstance(m, dict)]
        entry = next((m for m in listed if name in (m.get("name"), m.get("model"))), None)
        if entry is None:
            others = (
                "it lists no models"
                if not listed
                else f"it lists {len(listed)} other model{'s' if len(listed) != 1 else ''}"
            )
            raise ModelMissingError(
                f"the server on {server_name(self._address)} has no model {name} ({others}); "
                f"another Ollama may hold the port, or run `ollama pull {name}`"
            )
        shown = send_json(self._address, self._config, "POST", "/api/show", {"model": name})
        if shown.get("remote_host") or shown.get("remote_model"):
            raise LocalModelError(f"Ollama serves {name} from a remote host, not this machine")
        if entry.get("remote_host") or entry.get("remote_model"):
            raise LocalModelError(f"Ollama lists {name} as a remote model")
        size = int(entry.get("size") or 0)
        if size < MIN_LOCAL_MODEL_BYTES:
            raise LocalModelError(f"{name} is {size} bytes on disk, too small to be a local model")
        details = shown.get("details") or {}
        capabilities = [str(c) for c in shown.get("capabilities") or []]
        return LocalModelInfo(
            backend=Backend.OLLAMA,
            model=name,
            size_bytes=size,
            detail=" ".join(
                str(details.get(key) or "")
                for key in ("family", "parameter_size", "quantization_level")
            ).strip(),
            context=None,
            supports_thinking="thinking" in capabilities,
        )

    def _tags(self) -> dict[str, Any]:
        """Ollama's model list. A server that answers it in any other way is not Ollama."""
        not_ollama = (
            f"the server on {server_name(self._address)} does not answer as Ollama does; "
            "another server may hold the port"
        )
        try:
            tags = send_json(self._address, self._config, "GET", "/api/tags", None)
        except ModelUnreachableError, ModelTimeoutError:
            raise
        except ModelError as exc:
            raise ModelMissingError(not_ollama) from exc
        if not isinstance(tags.get("models", []), list):
            raise ModelMissingError(not_ollama)
        return tags

    def with_picture(self, message: Message, png: str) -> Message:
        return {**message, "images": [png]}

    def chat(
        self,
        messages: Sequence[Message],
        schema: Mapping[str, Any],
        *,
        think: bool,
        max_tokens: int | None = None,
    ) -> RawReply:
        body = {
            "model": self._config.name,
            "messages": list(messages),
            "stream": False,
            "think": think,
            "format": dict(schema),
            "truncate": False,
            "keep_alive": f"{self._config.keep_loaded_minutes}m",
            "options": {
                "num_ctx": self._config.num_ctx,
                "temperature": self._config.temperature,
                # Else Windows keeps the 6 GB already on the card in RAM too (docs/all-day.md).
                "use_mmap": False,
                **({} if max_tokens is None else {"num_predict": max_tokens}),
            },
        }
        started = time.perf_counter()
        answer = send_json(self._address, self._config, "POST", "/api/chat", body)
        wall_ms = (time.perf_counter() - started) * 1000
        message = answer.get("message")
        if not isinstance(message, dict):
            raise ModelError("Ollama's answer has no message")
        return RawReply(
            content=str(message.get("content") or ""),
            thinking=str(message.get("thinking") or ""),
            prompt_tokens=int(answer.get("prompt_eval_count") or 0),
            completion_tokens=int(answer.get("eval_count") or 0),
            prompt_ms=_ns_to_ms(answer.get("prompt_eval_duration")),
            generation_ms=_ns_to_ms(answer.get("eval_duration")),
            load_ms=_ns_to_ms(answer.get("load_duration")),
            wall_ms=wall_ms,
        )


class LlamaServerBackend:
    """llama.cpp's `llama-server`, through its OpenAI-compatible chat API."""

    def __init__(self, config: ModelConfig, address: LoopbackAddress) -> None:
        self._config = config
        self._address = address

    @property
    def config(self) -> ModelConfig:
        return self._config

    def verify_local(self) -> LocalModelInfo:
        where = server_name(self._address)
        try:
            props = send_json(self._address, self._config, "GET", "/props", None)
        except ModelUnreachableError, ModelTimeoutError:
            raise
        except ModelError as exc:
            raise ModelMissingError(
                f"the server on {where} does not answer as llama-server does; "
                "another server may hold the port"
            ) from exc
        model_path = str(props.get("model_path") or "")
        if not model_path or "://" in model_path:
            raise LocalModelError("llama-server does not report a local model file")
        local = local_file(model_path)
        if local is None:
            raise LocalModelError(f"llama-server's model file {model_path} is not on this machine")
        size = local.stat().st_size
        if size < MIN_LOCAL_MODEL_BYTES:
            raise LocalModelError(f"{local.name} is {size} bytes, too small to be a model file")
        served = {local.name, local.stem}
        models = send_json(self._address, self._config, "GET", "/v1/models", None)
        served |= {str(m.get("id")) for m in models.get("data") or [] if m.get("id")}
        if self._config.name not in served:
            raise ModelMissingError(
                f"the server on {where} has no model {self._config.name} (it serves "
                f"{local.name}); another llama-server may hold the port"
            )
        settings = props.get("default_generation_settings") or {}
        context = int(settings.get("n_ctx") or props.get("n_ctx") or 0) or None
        if context is not None and context < self._config.num_ctx:
            raise LocalModelError(
                f"llama-server's context is {context} tokens, below num_ctx "
                f"{self._config.num_ctx}: restart it with -c {self._config.num_ctx} or more"
            )
        return LocalModelInfo(
            backend=Backend.LLAMA_SERVER,
            model=self._config.name,
            size_bytes=size,
            detail=local.name,
            context=context,
            supports_thinking=None,
        )

    def thinking_kwargs(self, think: bool) -> dict[str, Any]:
        """The chat template variables that turn thinking on or off for this model."""
        config = self._config
        if config.thinking_control is ThinkingControl.REASONING_EFFORT:
            effort = config.reasoning_effort_on if think else config.reasoning_effort_off
            return {"reasoning_effort": effort}
        return {"enable_thinking": think}

    def count_tokens(self, text: str) -> int:
        """How many tokens `text` is for the served model, from llama-server's tokenizer."""
        if not text:
            return 0
        answer = send_json(self._address, self._config, "POST", "/tokenize", {"content": text})
        tokens = answer.get("tokens")
        if not isinstance(tokens, list):
            raise ModelError("llama-server's tokenize answer has no tokens")
        return len(tokens)

    def with_picture(self, message: Message, png: str) -> Message:
        image = {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{png}"}}
        return {**message, "content": [image, {"type": "text", "text": message["content"]}]}

    def chat(
        self,
        messages: Sequence[Message],
        schema: Mapping[str, Any],
        *,
        think: bool,
        max_tokens: int | None = None,
    ) -> RawReply:
        body = {
            "model": self._config.name,
            "messages": list(messages),
            "stream": False,
            "temperature": self._config.temperature,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "answer", "schema": dict(schema), "strict": True},
            },
            "chat_template_kwargs": self.thinking_kwargs(think),
            **({} if max_tokens is None else {"max_tokens": max_tokens}),
        }
        started = time.perf_counter()
        answer = send_json(self._address, self._config, "POST", "/v1/chat/completions", body)
        wall_ms = (time.perf_counter() - started) * 1000
        choices = answer.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ModelError("llama-server's answer has no choices")
        message = choices[0].get("message")
        if not isinstance(message, dict):
            raise ModelError("llama-server's answer has no message")
        usage = answer.get("usage") or {}
        timings = answer.get("timings") or {}
        return RawReply(
            content=str(message.get("content") or ""),
            thinking=str(message.get("reasoning_content") or ""),
            prompt_tokens=int(timings.get("prompt_n") or usage.get("prompt_tokens") or 0),
            completion_tokens=int(
                timings.get("predicted_n") or usage.get("completion_tokens") or 0
            ),
            prompt_ms=float(timings.get("prompt_ms") or 0.0),
            generation_ms=float(timings.get("predicted_ms") or 0.0),
            load_ms=0.0,
            wall_ms=wall_ms,
        )


def local_file(model_path: str) -> Path | None:
    """`model_path` as a file on this machine, or None.

    llama-server may run on Windows while Hugo runs in WSL, so two Windows forms are mapped:

    - a drive path such as `C:\\models\\a.gguf`, looked for at `/mnt/c/models/a.gguf`;
    - a path into this WSL distribution, such as `\\\\wsl.localhost\\Ubuntu\\home\\me\\a.gguf`
      (or `\\\\wsl$\\...`), looked for at `/home/me/a.gguf`, but only when the distribution
      is the one Hugo runs in (`WSL_DISTRO_NAME`).
    """
    candidates = [Path(model_path)]
    windows = PureWindowsPath(model_path)
    if windows.drive.endswith(":"):
        candidates.append(Path("/mnt", windows.drive[0].lower(), *windows.parts[1:]))
    distro = os.environ.get("WSL_DISTRO_NAME", "")
    unc = re.match(r"^\\\\(?:wsl\.localhost|wsl\$)\\([^\\]+)\\(.+)$", model_path, re.I)
    if unc is not None and distro and unc.group(1).lower() == distro.lower():
        candidates.append(Path("/", *unc.group(2).split("\\")))
    return next((path for path in candidates if path.is_file()), None)


def _ns_to_ms(value: object) -> float:
    return float(value) / 1_000_000 if isinstance(value, int | float) else 0.0


def _rate(tokens: int, ms: float) -> float | None:
    return round(tokens / (ms / 1000), 1) if tokens > 0 and ms > 0 else None
