"""Live checks against the real local model servers. They use the GPU.

The Ollama test reads `hugo.toml`. The llama-server test runs only when
`HUGO_LLAMA_SERVER_URL` (a loopback URL) and `HUGO_LLAMA_SERVER_MODEL` (the served file name
or alias) are set. Each test skips itself when its server is unreachable or the model is
missing, and fails on anything else, including a cloud model.
"""

import os
from dataclasses import replace
from pathlib import Path

import pytest

from hugo.brain.store import Brain
from hugo.config import Backend, ModelConfig, load_config
from hugo.model.backends import make_backend
from hugo.model.client import DecisionStatus, ModelClient
from hugo.model.http import LocalModelError, ModelError
from hugo.model.selfcheck import run_selfcheck
from hugo.model.trace import TraceWriter
from tests.fakes import TEST_KEY

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]


def live_check(config: ModelConfig, tmp_path: Path, *, think: bool) -> None:
    client = ModelClient(
        make_backend(config),
        max_retries=2,
        boundary_key=TEST_KEY,
        brain=Brain.open(tmp_path / "state.db"),
        traces=TraceWriter(tmp_path / "traces"),
    )
    try:
        info = client.verify_local()
    except LocalModelError as exc:
        if "not downloaded" in str(exc):
            pytest.skip(str(exc))
        raise
    except ModelError as exc:
        pytest.skip(f"model server unreachable: {exc}")
    if think and info.supports_thinking is False:
        pytest.skip(f"{info.model} does not support thinking")
    report = run_selfcheck(client, Brain.open(tmp_path / "state.db"), think=think)
    statuses = [r.decision.status for r in report.results]
    print(f"\n{info.backend} {info.model} think={think}: {statuses}")
    for result in report.results:
        reply = result.decision.attempts[-1].reply
        if reply is not None:
            print(
                f"  {result.decision.output} expected {result.expected}, "
                f"{reply.prompt_tokens_per_s} / {reply.generation_tokens_per_s} tok/s"
            )
    assert statuses == [DecisionStatus.OK] * len(statuses)


@pytest.mark.parametrize("think", [False, True])
def test_ollama_answers_in_the_schema(tmp_path: Path, think: bool) -> None:
    config = load_config(REPO_ROOT / "hugo.toml").model
    if config.backend is not Backend.OLLAMA:
        pytest.skip("hugo.toml does not use Ollama")
    live_check(config, tmp_path, think=think)


@pytest.mark.parametrize("think", [False, True])
def test_llama_server_answers_in_the_schema(tmp_path: Path, think: bool) -> None:
    url = os.environ.get("HUGO_LLAMA_SERVER_URL")
    name = os.environ.get("HUGO_LLAMA_SERVER_MODEL")
    if not url or not name:
        pytest.skip("set HUGO_LLAMA_SERVER_URL and HUGO_LLAMA_SERVER_MODEL to run")
    base = load_config(REPO_ROOT / "hugo.toml").model
    config = replace(base, backend=Backend.LLAMA_SERVER, base_url=url.rstrip("/"), name=name)
    live_check(config, tmp_path, think=think)
