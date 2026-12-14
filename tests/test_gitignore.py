"""Secrets and personal data must never be committable. Checked with git itself."""

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        ".env.local",
        "secrets/gmail-token-personal.json",
        "secrets/gmail-client.json",
        "data/state.db",
        "data/MEMORY.md",
        "data/eval/emails.csv",
        "data/traces/run-1.jsonl",
        "data/bench/REPORT.md",
    ],
)
def test_secret_and_personal_paths_are_ignored(path: str) -> None:
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", "-q", path],
        cwd=REPO_ROOT,
        check=False,
    )
    assert result.returncode == 0, f"{path} is not gitignored"


def test_the_env_example_is_not_ignored() -> None:
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", "-q", ".env.example"], cwd=REPO_ROOT, check=False
    )
    assert result.returncode == 1
