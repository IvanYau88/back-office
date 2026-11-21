"""INTEGRATION TEST: runs one case of each eval suite on the real local Ollama.

Skipped automatically when Ollama is unreachable or the configured model is not installed.
Run it alone with:  uv run pytest -m integration -s
It loads the model from back-office.toml, so do not run it during a full eval run.
"""

import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from back_office.config import load_config
from back_office.evals.cases import SuiteCases, load_all
from back_office.evals.results import AttemptRecord, ModelRecord, read_results
from back_office.evals.runner import run_eval
from back_office.evals.suites import ErrorKind

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]


def installed_models(base_url: str) -> list[str] | None:
    try:
        with urllib.request.urlopen(f"{base_url}/api/tags", timeout=2) as response:
            data = json.load(response)
    except urllib.error.URLError, OSError, ValueError:
        return None
    return [m["name"] for m in data.get("models", [])]


def test_one_case_per_suite_runs_end_to_end(tmp_path: Path) -> None:
    config = load_config(REPO_ROOT / "back-office.toml")
    models = installed_models(config.model.base_url)
    if models is None:
        pytest.skip(f"Ollama is not reachable at {config.model.base_url}")
    if config.model.name not in models:
        pytest.skip(f"model {config.model.name} is not installed")
    suites = [
        SuiteCases(s.suite, s.cases[:1], s.context, s.hashes)
        for s in load_all(REPO_ROOT / "evals" / "cases")
    ]
    results = tmp_path / "results.jsonl"
    lines: list[str] = []
    run_eval(
        [config.model],
        suites,
        runs=1,
        results_path=results,
        max_retries=config.limits.max_retries,
        progress=lines.append,
    )
    records = read_results(results)
    model = next(r for r in records if isinstance(r, ModelRecord))
    attempts = [r for r in records if isinstance(r, AttemptRecord)]
    assert not model.skipped
    assert model.loaded_bytes > 0
    assert len(attempts) == len(suites)
    assert all(a.error_kind is not ErrorKind.TRANSPORT for a in attempts)
    print("\n" + "\n".join(lines))
