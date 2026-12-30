from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from hugo.config import Backend, ModelConfig, ThinkingControl
from hugo.model.backends import (
    LlamaServerBackend,
    OllamaBackend,
    local_file,
    make_backend,
)
from hugo.model.http import (
    ContextOverflowError,
    LocalModelError,
    ModelError,
    ModelMissingError,
    ModelUnreachableError,
)
from tests.fakes import FakeLlamaServer, FakeOllama, model_config

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"label": {"enum": ["promo", "spam"]}},
    "required": ["label"],
}


def ollama(fake: FakeOllama, **kwargs: Any) -> OllamaBackend:
    backend = make_backend(model_config(fake, name=fake.name, **kwargs))
    assert isinstance(backend, OllamaBackend)
    return backend


def model_file(tmp_path: Path, name: str = "gemma-4-12b-it-Q4_K_M.gguf") -> Path:
    path = tmp_path / name
    with path.open("wb") as stream:
        stream.truncate(200_000_000)  # a sparse file: big on paper, nothing written
    return path


def llama(fake: FakeLlamaServer, name: str, **kwargs: Any) -> LlamaServerBackend:
    backend = make_backend(model_config(fake, backend=Backend.LLAMA_SERVER, name=name, **kwargs))
    assert isinstance(backend, LlamaServerBackend)
    return backend


# --- Ollama: is the model local? ------------------------------------------------------------


def test_a_downloaded_ollama_model_is_verified() -> None:
    info = ollama(FakeOllama()).verify_local()
    assert info.backend is Backend.OLLAMA
    assert info.model == "gemma4:12b-it-q4_K_M"
    assert info.size_bytes == 8_000_000_000
    assert info.detail == "gemma4 11.9B Q4_K_M"
    assert info.supports_thinking is True


@pytest.mark.parametrize(
    "name", ["gpt-oss:120b-cloud", "qwen3-coder:480b-cloud", "deepseek-v3.1:671b-cloud", "x:cloud"]
)
def test_an_ollama_cloud_tag_is_refused_before_any_request(name: str) -> None:
    fake = FakeOllama(name=name)
    with pytest.raises(LocalModelError, match="cloud model"):
        ollama(fake).verify_local()
    assert fake.requests == []


@pytest.mark.parametrize(
    "extra", [{"remote_host": "https://ollama.com:443"}, {"remote_model": "gpt-oss:120b"}]
)
def test_an_ollama_model_served_remotely_is_refused(extra: dict[str, Any]) -> None:
    with pytest.raises(LocalModelError, match="remote"):
        ollama(FakeOllama(name="renamed-model", show_extra=extra)).verify_local()


def test_a_tiny_ollama_entry_is_not_a_local_model() -> None:
    with pytest.raises(LocalModelError, match="too small"):
        ollama(FakeOllama(size=384)).verify_local()


def test_a_model_that_is_not_downloaded_is_refused() -> None:
    fake = FakeOllama()
    backend = make_backend(model_config(fake, name="gemma4:27b"))
    with pytest.raises(ModelError):
        backend.verify_local()


def test_an_ollama_with_no_models_names_the_cause() -> None:
    """The outage of 2026-12-17: a second, empty Ollama held the port."""
    fake = FakeOllama(listed=())
    backend = ollama(fake)
    with pytest.raises(ModelMissingError) as caught:
        backend.verify_local()
    where = backend.config.base_url.removeprefix("http://")
    assert str(caught.value) == (
        f"the server on {where} has no model gemma4:12b-it-q4_K_M "
        "(it lists no models); another Ollama may hold the port, "
        "or run `ollama pull gemma4:12b-it-q4_K_M`"
    )
    assert [path for _, path, _ in fake.requests] == ["/api/tags"]


def test_an_ollama_with_other_models_names_how_many() -> None:
    fake = FakeOllama(listed=("gemma4:26b-a4b-it-qat", "qwen4:35b"))
    with pytest.raises(ModelMissingError, match=r"\(it lists 2 other models\); another Ollama"):
        ollama(fake).verify_local()


def test_a_server_that_is_not_ollama_is_named(tmp_path: Path) -> None:
    fake = FakeLlamaServer(model_path=str(model_file(tmp_path)))
    backend = make_backend(model_config(fake, name="gemma4:12b-it-q4_K_M"))
    with pytest.raises(ModelMissingError, match="does not answer as Ollama does; another server"):
        backend.verify_local()


def test_a_llama_server_address_held_by_ollama_is_named() -> None:
    fake = FakeOllama()
    backend = make_backend(model_config(fake, backend=Backend.LLAMA_SERVER, name="gemma"))
    with pytest.raises(ModelMissingError, match="does not answer as llama-server does"):
        backend.verify_local()


def test_no_server_at_all_is_unreachable_not_missing() -> None:
    def refused(method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        raise ConnectionRefusedError(111, "Connection refused")

    with pytest.raises(ModelUnreachableError, match="cannot reach the model server"):
        make_backend(model_config(refused)).verify_local()


def test_the_ollama_chat_request_constrains_output_to_the_schema() -> None:
    fake = FakeOllama(answers=['{"label": "promo"}'])
    reply = ollama(fake).chat([{"role": "user", "content": "hi"}], SCHEMA, think=True)
    (body,) = fake.chats
    assert body["format"] == SCHEMA
    assert body["think"] is True
    assert body["stream"] is False
    assert body["truncate"] is False
    assert body["keep_alive"] == "5m"
    assert body["options"] == {"num_ctx": 4096, "temperature": 0.0, "use_mmap": False}
    assert reply.content == '{"label": "promo"}'
    assert (reply.prompt_tokens, reply.completion_tokens) == (600, 12)
    assert reply.prompt_ms == 400.0
    assert reply.prompt_tokens_per_s == 1500.0
    assert reply.generation_tokens_per_s == 60.0


def test_an_ollama_context_overflow_is_its_own_error() -> None:
    fake = FakeOllama(answers=[{"error": "the input length exceeds the available context size"}])
    with pytest.raises(ContextOverflowError):
        ollama(fake).chat([], SCHEMA, think=False)


# --- llama-server: is the model local? -------------------------------------------------------


def test_a_llama_server_serving_a_local_file_is_verified(tmp_path: Path) -> None:
    path = model_file(tmp_path)
    info = llama(FakeLlamaServer(str(path)), "gemma-4-12b-it-Q4_K_M").verify_local()
    assert info.backend is Backend.LLAMA_SERVER
    assert info.detail == path.name
    assert info.context == 8192
    assert info.supports_thinking is None


def test_the_configured_name_may_be_the_file_name_or_the_alias(tmp_path: Path) -> None:
    path = model_file(tmp_path)
    llama(FakeLlamaServer(str(path)), path.name).verify_local()
    llama(FakeLlamaServer(str(path), alias="gemma4-local"), "gemma4-local").verify_local()


def test_a_llama_server_serving_another_model_is_refused(tmp_path: Path) -> None:
    path = model_file(tmp_path)
    with pytest.raises(ModelMissingError, match=r"has no model qwen4 \(it serves gemma-4-12b"):
        llama(FakeLlamaServer(str(path)), "qwen4").verify_local()


@pytest.mark.parametrize("model_path", ["", "https://huggingface.co/x/y.gguf", "/nowhere/x.gguf"])
def test_a_llama_server_without_a_local_file_is_refused(model_path: str) -> None:
    with pytest.raises(LocalModelError):
        llama(FakeLlamaServer(model_path), "x").verify_local()


def test_a_llama_server_with_a_small_context_is_refused(tmp_path: Path) -> None:
    path = model_file(tmp_path)
    fake = FakeLlamaServer(str(path), n_ctx=2048)
    with pytest.raises(LocalModelError, match="-c 4096"):
        llama(fake, path.stem).verify_local()


def test_a_tiny_file_is_not_a_model(tmp_path: Path) -> None:
    path = tmp_path / "x.gguf"
    path.write_bytes(b"GGUF")
    with pytest.raises(LocalModelError, match="too small"):
        llama(FakeLlamaServer(str(path)), "x").verify_local()


def test_a_windows_model_path_is_found_under_mnt(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def is_file(self: Path) -> bool:
        seen.append(str(self))
        return str(self) == "/mnt/d/models/gemma.gguf"

    monkeypatch.setattr(Path, "is_file", is_file)
    assert local_file("D:\\models\\gemma.gguf") == Path("/mnt/d/models/gemma.gguf")
    assert local_file("/home/me/gemma.gguf") is None


def test_the_llama_server_request_constrains_output_and_sets_thinking(tmp_path: Path) -> None:
    path = model_file(tmp_path)
    fake = FakeLlamaServer(str(path), answers=['{"label": "spam"}'])
    reply = llama(fake, path.stem).chat([{"role": "user", "content": "hi"}], SCHEMA, think=False)
    (body,) = fake.chats
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "answer", "schema": SCHEMA, "strict": True},
    }
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["temperature"] == 0.0
    assert reply.content == '{"label": "spam"}'
    assert reply.prompt_tokens_per_s == 2000.0
    assert reply.generation_tokens_per_s == 80.0


def test_a_llama_server_error_is_reported(tmp_path: Path) -> None:
    path = model_file(tmp_path)
    fake = FakeLlamaServer(
        str(path),
        answers=[{"error": {"message": "the request exceeds the available context size"}}],
    )
    with pytest.raises(ContextOverflowError):
        llama(fake, path.stem).chat([], SCHEMA, think=False)


def test_a_backend_needs_exactly_a_model_config() -> None:
    class Sneaky(ModelConfig):
        pass

    config = Sneaky(
        backend=Backend.OLLAMA,
        name="m",
        base_url="http://127.0.0.1:11434",
        num_ctx=1,
        temperature=0.0,
        connect_timeout_s=1.0,
        request_timeout_s=1.0,
    )
    with pytest.raises(LocalModelError):
        make_backend(config)


@pytest.mark.parametrize(
    "model_path",
    [
        "\\\\wsl.localhost\\Ubuntu\\home\\me\\models\\inkling.gguf",
        "\\\\wsl$\\Ubuntu\\home\\me\\models\\inkling.gguf",
    ],
)
def test_a_path_into_this_wsl_distribution_is_found(
    monkeypatch: pytest.MonkeyPatch, model_path: str
) -> None:
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    monkeypatch.setattr(Path, "is_file", lambda self: str(self) == "/home/me/models/inkling.gguf")
    assert local_file(model_path) == Path("/home/me/models/inkling.gguf")


def test_a_path_into_another_wsl_distribution_is_not_local(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    monkeypatch.setattr(Path, "is_file", lambda self: str(self).startswith("/home/"))
    assert local_file("\\\\wsl.localhost\\Debian\\home\\me\\a.gguf") is None
    monkeypatch.delenv("WSL_DISTRO_NAME")
    assert local_file("\\\\wsl.localhost\\Ubuntu\\home\\me\\a.gguf") is None


def test_llama_server_reporting_a_wsl_path_is_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = model_file(tmp_path, "Inkling-2-Mini-UD-Q3_K_XL.gguf")
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    unc = "\\\\wsl.localhost\\Ubuntu" + str(path).replace("/", "\\")
    info = llama(FakeLlamaServer(unc), "Inkling-2-Mini-UD-Q3_K_XL").verify_local()
    assert info.detail == "Inkling-2-Mini-UD-Q3_K_XL.gguf"


def test_reasoning_effort_control_sends_the_configured_efforts(tmp_path: Path) -> None:
    path = model_file(tmp_path, "Inkling-2-Mini-UD-Q3_K_XL.gguf")
    fake = FakeLlamaServer(str(path), answers=['{"label": "spam"}', '{"label": "spam"}'])
    config = replace(
        model_config(fake, backend=Backend.LLAMA_SERVER, name=path.stem),
        thinking_control=ThinkingControl.REASONING_EFFORT,
        reasoning_effort_off="none",
        reasoning_effort_on=0.9,
    )
    backend = make_backend(config)
    backend.chat([], SCHEMA, think=False)
    backend.chat([], SCHEMA, think=True)
    assert [body["chat_template_kwargs"] for body in fake.chats] == [
        {"reasoning_effort": "none"},
        {"reasoning_effort": 0.9},
    ]


def test_llama_server_counts_reasoning_tokens_with_its_tokenizer(tmp_path: Path) -> None:
    path = model_file(tmp_path)
    backend = llama(FakeLlamaServer(str(path)), path.stem)
    assert backend.count_tokens("") == 0
    assert backend.count_tokens("one two three") == 3
