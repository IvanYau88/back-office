from typing import Any

import pytest

from back_office.adapter import (
    AdapterError,
    ContextOverflowError,
    OllamaAdapter,
    ToolCall,
    ToolSpec,
)
from tests.fakes import make_config

OLLAMA_REPLY: dict[str, Any] = {
    "model": "fake-model",
    "message": {
        "role": "assistant",
        "content": "",
        "thinking": "I should read the file.",
        "tool_calls": [{"function": {"name": "read_text_file", "arguments": {"path": "a.txt"}}}],
    },
    "done": True,
    "prompt_eval_count": 120,
    "eval_count": 30,
}

SPEC = ToolSpec("read_text_file", "Read.", {"type": "object", "properties": {}})


class Recorder:
    def __init__(self, response: dict[str, Any]) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((path, body))
        return self.response


def adapter(recorder: Recorder, tmp_path: Any) -> OllamaAdapter:
    return OllamaAdapter(make_config(tmp_path).model, transport=recorder)


def test_request_body_comes_from_config(tmp_path: Any) -> None:
    recorder = Recorder(OLLAMA_REPLY)
    adapter(recorder, tmp_path).chat([{"role": "user", "content": "hi"}], [SPEC])
    path, body = recorder.calls[0]
    assert path == "/api/chat"
    assert body["model"] == "fake-model"
    assert body["stream"] is False
    assert body["think"] is False
    assert body["truncate"] is False
    assert body["options"] == {"num_ctx": 4096, "temperature": 0.0}
    assert body["messages"] == [{"role": "user", "content": "hi"}]
    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "read_text_file",
                "description": "Read.",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]


def test_no_tools_key_when_no_tools(tmp_path: Any) -> None:
    recorder = Recorder(OLLAMA_REPLY)
    adapter(recorder, tmp_path).chat([], [])
    assert "tools" not in recorder.calls[0][1]


def test_parses_result(tmp_path: Any) -> None:
    result = adapter(Recorder(OLLAMA_REPLY), tmp_path).chat([], [SPEC])
    assert result.tool_calls == (ToolCall("read_text_file", {"path": "a.txt"}),)
    assert result.content == ""
    assert result.thinking == "I should read the file."
    assert (result.prompt_tokens, result.completion_tokens, result.total_tokens) == (120, 30, 150)
    assert result.model == "fake-model"
    assert result.duration_ms >= 0


def test_plain_text_reply(tmp_path: Any) -> None:
    reply = {"message": {"role": "assistant", "content": "done"}}
    result = adapter(Recorder(reply), tmp_path).chat([], [])
    assert result.content == "done"
    assert result.tool_calls == ()
    assert result.total_tokens == 0


def test_error_response_raises(tmp_path: Any) -> None:
    with pytest.raises(AdapterError, match="model 'x' not found") as info:
        adapter(Recorder({"error": "model 'x' not found"}), tmp_path).chat([], [])
    assert not isinstance(info.value, ContextOverflowError)


def test_refused_over_long_prompt_raises_context_overflow(tmp_path: Any) -> None:
    error = (
        "request (6040 tokens) exceeds the available context size (1024 tokens), try increasing it"
    )
    with pytest.raises(ContextOverflowError, match="6040 tokens"):
        adapter(Recorder({"error": error}), tmp_path).chat([], [])


def test_missing_message_raises(tmp_path: Any) -> None:
    with pytest.raises(AdapterError, match="no message"):
        adapter(Recorder({"done": True}), tmp_path).chat([], [])


def test_malformed_tool_call_raises(tmp_path: Any) -> None:
    reply = {"message": {"content": "", "tool_calls": [{"function": {}}]}}
    with pytest.raises(AdapterError, match="malformed tool call"):
        adapter(Recorder(reply), tmp_path).chat([], [])
