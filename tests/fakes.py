"""Test doubles: a scripted model adapter and helpers to build config and replies."""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from back_office.adapter import ChatResult, Message, ToolCall, ToolSpec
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
    secrets_dir = tmp_path / "secrets"
    return GmailConfig(
        secrets_dir=secrets_dir,
        client_file=secrets_dir / "gmail-client.json",
        app_mode=mode,
        login_timeout_s=5.0,
        request_timeout_s=1.0,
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
