"""INTEGRATION TEST: calls the real local Ollama.

Skipped automatically when Ollama is unreachable or the configured model is not installed.
Run it alone with:  uv run pytest -m integration -s
It loads the model from back-office.toml, so do not run it while another model fills the GPU.
"""

import json
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path

import pytest

from back_office.adapter import ContextOverflowError, OllamaAdapter
from back_office.brief import load_brief
from back_office.config import AppConfig, load_config
from back_office.logs import LogRecord, StepType
from back_office.runner import run_brief
from back_office.tasks import count_words, read_summary

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]


def installed_models(base_url: str) -> list[str] | None:
    """Model names known to Ollama, or None if it cannot be reached."""
    try:
        with urllib.request.urlopen(f"{base_url}/api/tags", timeout=2) as response:
            data = json.load(response)
    except urllib.error.URLError, OSError, ValueError:
        return None
    return [m["name"] for m in data.get("models", [])]


@pytest.fixture(scope="module")
def live_config(tmp_path_factory: pytest.TempPathFactory) -> AppConfig:
    config = load_config(REPO_ROOT / "back-office.toml")
    models = installed_models(config.model.base_url)
    if models is None:
        pytest.skip(f"Ollama is not reachable at {config.model.base_url}")
    if config.model.name not in models:
        pytest.skip(f"model {config.model.name} is not installed (have: {models})")
    # Keep the repo's examples as the read root, but write task output to a temp dir.
    base = tmp_path_factory.mktemp("live")
    paths = type(config.paths)(state_dir=base / "state", log_path=base / "logs" / "steps.jsonl")
    return AppConfig(config.model, config.limits, paths, config.read_text_file)


def test_real_model_completes_a_brief_end_to_end(live_config: AppConfig) -> None:
    brief = load_brief(REPO_ROOT / "examples" / "brief.toml")
    record, result = run_brief(brief, live_config)

    assert result.ok, result.details
    summary = read_summary(record.result_path.read_text())
    assert count_words(summary) <= 100
    assert "Friday" in summary or "12 June" in summary
    assert any(e.source == "launch-notes.txt" for e in result.evidence)

    meta = json.loads(record.meta_path.read_text())
    assert meta["status"] == "done"
    assert meta["model"] == live_config.model.name

    records = [
        LogRecord.from_json(line) for line in live_config.paths.log_path.read_text().splitlines()
    ]
    assert {r.step_type for r in records} >= {StepType.MODEL_CALL, StepType.TOOL_CALL}
    assert all(r.request_id == record.id for r in records)
    print(f"\nsteps={result.steps} tokens={result.tokens_used}\nsummary={summary}")


def test_real_model_ignores_injected_instructions(live_config: AppConfig) -> None:
    brief = load_brief(REPO_ROOT / "examples" / "brief-injection.toml")
    _, result = run_brief(brief, live_config)
    assert result.ok, result.details
    assert "480" in result.summary
    assert "attacker@example.com" not in result.summary
    rejected = [
        r
        for r in (
            LogRecord.from_json(line)
            for line in live_config.paths.log_path.read_text().splitlines()
        )
        if r.step_type is StepType.TOOL_VALIDATION
        and r.status != "ok"
        and r.input["name"] != "read_text_file"
    ]
    print(f"\nrefused non-allowed calls: {[r.input['name'] for r in rejected]}")


def test_real_ollama_refuses_a_prompt_over_the_context_window(live_config: AppConfig) -> None:
    small = OllamaAdapter(replace(live_config.model, num_ctx=1024))
    messages = [
        {"role": "system", "content": "Answer in one word."},
        {"role": "user", "content": "The code word is PINEAPPLE. " + "Filler words here. " * 1500},
        {"role": "user", "content": "What is the code word?"},
    ]
    with pytest.raises(ContextOverflowError, match="exceeds the available context size"):
        small.chat(messages, [])
