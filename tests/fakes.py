"""Test doubles: a scripted model adapter and helpers to build config and replies."""

import json
from collections.abc import Callable, Sequence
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
