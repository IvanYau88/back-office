import http.client
from typing import Any

import pytest

from back_office.adapter import (
    AdapterError,
    AdapterTimeoutError,
    ContextOverflowError,
    LoadedModel,
    MalformedResponseError,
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
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def __call__(self, method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        self.calls.append((method, path, body))
        return self.response


def adapter(recorder: Recorder, tmp_path: Any) -> OllamaAdapter:
    return OllamaAdapter(make_config(tmp_path).model, transport=recorder)


def test_request_body_comes_from_config(tmp_path: Any) -> None:
    recorder = Recorder(OLLAMA_REPLY)
    adapter(recorder, tmp_path).chat([{"role": "user", "content": "hi"}], [SPEC])
    method, path, body = recorder.calls[0]
    assert (method, path) == ("POST", "/api/chat")
    assert body is not None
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
    body = recorder.calls[0][2]
    assert body is not None
    assert "tools" not in body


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


@pytest.mark.parametrize(
    "error",
    [
        "invalid character '.' looking for beginning of value",
        "error parsing tool call: raw='{\"path\": ...}', err=unexpected end of JSON input",
        "unexpected end of JSON input",
    ],
)
def test_a_tool_call_parse_error_is_invalid_output_not_transport(tmp_path: Any, error: str) -> None:
    with pytest.raises(MalformedResponseError, match="could not parse the model output"):
        adapter(Recorder({"error": error}), tmp_path).chat([], [])


def test_host_queries_keep_a_parse_looking_error_as_a_plain_adapter_error(tmp_path: Any) -> None:
    # Only /api/chat can carry a model's tool call, so the other endpoints are unaffected.
    routes = Recorder({"error": "invalid character '.' looking for beginning of value"})
    with pytest.raises(AdapterError) as info:
        adapter(routes, tmp_path).server_version()
    assert not isinstance(info.value, MalformedResponseError)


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
    with pytest.raises(MalformedResponseError, match="malformed tool call"):
        adapter(Recorder(reply), tmp_path).chat([], [])


class Routes:
    """Answers each (method, path) with a canned response."""

    def __init__(self, routes: dict[tuple[str, str], dict[str, Any]]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def __call__(self, method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        self.calls.append((method, path, body))
        return self.routes[(method, path)]


def test_describe_reads_show_and_tags(tmp_path: Any) -> None:
    routes = Routes(
        {
            ("POST", "/api/show"): {
                "details": {
                    "family": "qwen3",
                    "parameter_size": "14.8B",
                    "quantization_level": "Q4_K_M",
                },
                "license": "\n   Apache License\n     Version 2.0, January 2004\n\nTERMS",
                "capabilities": ["completion", "tools"],
            },
            ("GET", "/api/tags"): {
                "models": [{"name": "other", "size": 1}, {"name": "fake-model", "size": 9_000}]
            },
        }
    )
    info = OllamaAdapter(make_config(tmp_path).model, transport=routes).describe()
    assert info.family == "qwen3"
    assert info.parameter_size == "14.8B"
    assert info.quantization == "Q4_K_M"
    assert info.license == "Apache License Version 2.0, January 2004"
    assert info.capabilities == ("completion", "tools")
    assert info.disk_bytes == 9_000
    assert routes.calls[0] == ("POST", "/api/show", {"model": "fake-model"})


def test_describe_shortens_a_long_license(tmp_path: Any) -> None:
    routes = Routes(
        {
            ("POST", "/api/show"): {"license": "word " * 50},
            ("GET", "/api/tags"): {"models": []},
        }
    )
    info = OllamaAdapter(make_config(tmp_path).model, transport=routes).describe()
    assert len(info.license) == 60
    assert info.license.endswith("...")
    assert info.disk_bytes == 0
    assert info.capabilities == ()


def test_loaded_reports_gpu_share(tmp_path: Any) -> None:
    routes = Routes(
        {
            ("GET", "/api/ps"): {
                "models": [
                    {"name": "a", "size": 100, "size_vram": 100},
                    {"name": "b", "size": 100, "size_vram": 60},
                ]
            }
        }
    )
    loaded = OllamaAdapter(make_config(tmp_path).model, transport=routes).loaded()
    assert loaded == (LoadedModel("a", 100, 100), LoadedModel("b", 100, 60))
    assert [m.fully_on_gpu for m in loaded] == [True, False]


def test_unload_sets_keep_alive_zero(tmp_path: Any) -> None:
    routes = Routes({("POST", "/api/generate"): {"done": True}})
    adapter_ = OllamaAdapter(make_config(tmp_path).model, transport=routes)
    adapter_.unload()
    adapter_.unload("other")
    assert routes.calls == [
        ("POST", "/api/generate", {"model": "fake-model", "keep_alive": 0}),
        ("POST", "/api/generate", {"model": "other", "keep_alive": 0}),
    ]


def test_server_version_and_host_errors(tmp_path: Any) -> None:
    routes = Routes(
        {("GET", "/api/version"): {"version": "0.40.16"}, ("GET", "/api/ps"): {"error": "boom"}}
    )
    adapter_ = OllamaAdapter(make_config(tmp_path).model, transport=routes)
    assert adapter_.server_version() == "0.40.16"
    with pytest.raises(AdapterError, match="boom"):
        adapter_.loaded()


class StalledConnection:
    """Connects, then times out waiting for the response, like a model stuck generating."""

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.sock = None

    def connect(self) -> None:
        pass

    def request(self, *args: Any, **kwargs: Any) -> None:
        pass

    def getresponse(self) -> Any:
        raise TimeoutError("timed out")

    def close(self) -> None:
        pass


class RefusedConnection(StalledConnection):
    def connect(self) -> None:
        raise ConnectionRefusedError("refused")


def test_a_stalled_request_is_a_timeout_error(tmp_path: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(http.client, "HTTPConnection", StalledConnection)
    with pytest.raises(AdapterTimeoutError, match="timed out"):
        OllamaAdapter(make_config(tmp_path).model).chat([], [])


def test_a_refused_connection_is_not_a_timeout(tmp_path: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(http.client, "HTTPConnection", RefusedConnection)
    with pytest.raises(AdapterError, match="cannot reach") as info:
        OllamaAdapter(make_config(tmp_path).model).loaded()
    assert not isinstance(info.value, AdapterTimeoutError)
