"""Test doubles: config, and fake model servers below our HTTP code, at `http.client`.

`conftest.py` routes `http.client.HTTPConnection` to a fake registered on a loopback port, so
every line of `hugo.model` runs in tests and nothing above the socket is replaced.
"""

import http.client
import io
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hugo.config import (
    AppConfig,
    Backend,
    Limits,
    MailConfig,
    ModelConfig,
    PathsConfig,
    TriageConfig,
)
from hugo.secret import Secret

type Handler = Callable[[str, str, dict[str, Any] | None], dict[str, Any]]
"""Answers (method, path, JSON body or None) with a decoded JSON reply."""

FAKE_PORTS: dict[int, Handler] = {}
"""Loopback ports a fake answers on in this test. Cleared after each test by `conftest.py`."""

_ports = iter(range(40_000, 60_000))
_REAL_HTTP_CONNECTION = http.client.HTTPConnection

MODEL_BYTES = 8_000_000_000


def fake_port(handler: Handler) -> int:
    port = next(_ports)
    FAKE_PORTS[port] = handler
    return port


def model_config(
    handler: Handler,
    *,
    backend: Backend = Backend.OLLAMA,
    name: str = "gemma4:12b-it-q4_K_M",
    num_ctx: int = 4096,
) -> ModelConfig:
    return ModelConfig(
        backend=backend,
        name=name,
        base_url=f"http://127.0.0.1:{fake_port(handler)}",
        num_ctx=num_ctx,
        temperature=0.0,
        connect_timeout_s=1.0,
        request_timeout_s=1.0,
    )


def make_config(tmp_path: Path, *, max_retries: int = 2) -> AppConfig:
    return AppConfig(
        model=ModelConfig(
            backend=Backend.OLLAMA,
            name="fake-model",
            base_url="http://127.0.0.1:11434",
            num_ctx=4096,
            temperature=0.0,
            connect_timeout_s=1.0,
            request_timeout_s=1.0,
        ),
        limits=Limits(max_retries=max_retries),
        paths=PathsConfig(
            data_dir=tmp_path / "data",
            skills_dir=tmp_path / "skills",
            env_file=tmp_path / ".env",
        ),
        mail=MailConfig(host="imap.mail.yahoo.com", timeout_s=5.0),
        triage=TriageConfig(inbox_limit=10, spam_limit=5, history_days=7, allow_moves=False),
    )


@dataclass
class FakeOllama:
    """An Ollama that serves `name`, answering chat with the scripted contents in order.

    A scripted item that is a dict is sent as the whole reply, such as `{"error": "..."}`.
    """

    name: str = "gemma4:12b-it-q4_K_M"
    size: int = MODEL_BYTES
    capabilities: tuple[str, ...] = ("completion", "thinking")
    show_extra: dict[str, Any] = field(default_factory=dict)
    answers: list[str | dict[str, Any]] = field(default_factory=list)
    requests: list[tuple[str, str, dict[str, Any] | None]] = field(default_factory=list)
    listed: tuple[str, ...] | None = None  # the models /api/tags lists, if not just `name`

    def __call__(self, method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        self.requests.append((method, path, body))
        if path == "/api/show":
            if body is None or body.get("model") != self.name:
                return {"error": f"model '{body and body.get('model')}' not found"}
            return {
                "details": {
                    "family": "gemma4",
                    "parameter_size": "11.9B",
                    "quantization_level": "Q4_K_M",
                },
                "capabilities": list(self.capabilities),
                **self.show_extra,
            }
        if path == "/api/tags":
            names = (self.name,) if self.listed is None else self.listed
            return {"models": [{"name": n, "model": n, "size": self.size} for n in names]}
        if path == "/api/chat":
            if not self.answers:
                raise AssertionError("the model was asked more often than the test scripted")
            item = self.answers.pop(0)
            if isinstance(item, dict):
                return item
            return {
                "message": {"role": "assistant", "content": item, "thinking": ""},
                "done": True,
                "prompt_eval_count": 600,
                "prompt_eval_duration": 400_000_000,
                "eval_count": 12,
                "eval_duration": 200_000_000,
                "load_duration": 5_000_000,
            }
        return {"error": f"unexpected path {path}"}

    @property
    def chats(self) -> list[dict[str, Any]]:
        return [body for _, path, body in self.requests if path == "/api/chat" and body]


@dataclass
class FakeLlamaServer:
    """A llama-server serving the file at `model_path`, answering chat in order."""

    model_path: str
    n_ctx: int = 8192
    alias: str | None = None
    thinking: str = ""  # reasoning_content sent with every answer
    answers: list[str | dict[str, Any]] = field(default_factory=list)
    requests: list[tuple[str, str, dict[str, Any] | None]] = field(default_factory=list)

    def __call__(self, method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        self.requests.append((method, path, body))
        if path == "/props":
            return {
                "model_path": self.model_path,
                "default_generation_settings": {"n_ctx": self.n_ctx},
            }
        if path == "/v1/models":
            name = self.alias or Path(self.model_path.replace("\\", "/")).name
            return {"object": "list", "data": [{"id": name, "object": "model"}]}
        if path == "/tokenize":
            content = str((body or {}).get("content") or "")
            return {"tokens": list(range(len(content.split())))}
        if path == "/v1/chat/completions":
            if not self.answers:
                raise AssertionError("the model was asked more often than the test scripted")
            item = self.answers.pop(0)
            if isinstance(item, dict):
                return item
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": item,
                            "reasoning_content": self.thinking,
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 600, "completion_tokens": 12},
                "timings": {
                    "prompt_n": 600,
                    "prompt_ms": 300.0,
                    "predicted_n": 12,
                    "predicted_ms": 150.0,
                },
            }
        return {"error": {"message": f"unexpected path {path}", "type": "not_found"}}

    @property
    def chats(self) -> list[dict[str, Any]]:
        return [b for _, path, b in self.requests if path == "/v1/chat/completions" and b]


class _FakeResponse:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = io.BytesIO(body)

    def read(self, amount: int | None = None) -> bytes:
        return self._body.read(amount)


class _FakeConnection:
    """Just the part of `HTTPConnection` that `hugo.model.http` uses. Opens no socket."""

    sock = None

    def __init__(self, handler: Handler) -> None:
        self._handler = handler
        self._response: _FakeResponse | None = None

    def connect(self) -> None:
        pass

    def request(
        self, method: str, path: str, body: bytes | None = None, headers: object = None
    ) -> None:
        decoded = None if body is None else json.loads(body)
        answer = self._handler(method, path, decoded)
        status = 500 if "error" in answer else 200
        self._response = _FakeResponse(status, json.dumps(answer).encode("utf-8"))

    def getresponse(self) -> _FakeResponse:
        assert self._response is not None
        return self._response

    def close(self) -> None:
        pass


def http_connection(host: str, port: int | None = None, **kwargs: Any) -> Any:
    """Stands in for `http.client.HTTPConnection`: a registered loopback port gets its fake,
    and anything else gets the real class, so integration tests still reach a real server."""
    handler = FAKE_PORTS.get(port or 80)
    if host == "127.0.0.1" and handler is not None:
        return _FakeConnection(handler)
    return _REAL_HTTP_CONNECTION(host, port, **kwargs)


# A fixed boundary key for tests, so their prompts are repeatable. Never a real install's key.
TEST_KEY = Secret("5e" * 32)
