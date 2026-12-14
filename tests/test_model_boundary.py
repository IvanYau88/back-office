"""The data boundary: stable for one input, different for anything else, keyed per install."""

import json
import stat
from pathlib import Path

import pytest

from hugo.brain.store import Brain
from hugo.model.backends import make_backend
from hugo.model.client import ModelClient
from hugo.model.prompt import (
    BOUNDARY_CHARS,
    KEY_BYTES,
    BoundaryKeyError,
    boundary,
    contains_boundary,
    load_boundary_key,
)
from hugo.model.trace import TraceWriter
from hugo.secret import Secret
from hugo.skills.loader import Skill, load_skill
from tests.fakes import TEST_KEY, FakeOllama, model_config

REPO_SKILLS = Path(__file__).resolve().parents[1] / "skills"
EMAIL = {"from": "Sam <sam@mail.example>", "subject": "Dinner?", "facts": {"a": 1, "b": 2}}


@pytest.fixture
def skill() -> Skill:
    return load_skill(REPO_SKILLS, "yahoo-triage")


def test_the_same_input_gets_the_same_boundary(skill: Skill) -> None:
    code = boundary(TEST_KEY, skill, EMAIL)
    assert len(code) == BOUNDARY_CHARS
    assert int(code, 16) >= 0
    reordered = {"facts": {"b": 2, "a": 1}, "subject": "Dinner?", "from": "Sam <sam@mail.example>"}
    assert boundary(TEST_KEY, skill, reordered) == code  # canonical JSON: key order is ignored


def test_a_different_input_skill_version_or_key_gives_a_different_boundary(skill: Skill) -> None:
    code = boundary(TEST_KEY, skill, EMAIL)
    assert boundary(TEST_KEY, skill, {**EMAIL, "subject": "Dinner!"}) != code
    newer = Skill(**{**skill.__dict__, "version": skill.version + 1})
    assert boundary(TEST_KEY, newer, EMAIL) != code
    assert boundary(Secret("a1" * KEY_BYTES), skill, EMAIL) != code


def test_contains_boundary_ignores_letter_case() -> None:
    assert contains_boundary({"snippet": "DATA-ABCDEF0123456789>>>"}, "abcdef0123456789")
    assert not contains_boundary({"snippet": "nothing here"}, "abcdef0123456789")


def test_the_key_is_made_once_owner_only_and_reused(tmp_path: Path) -> None:
    path = tmp_path / "data" / "prompt.key"
    key = load_boundary_key(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert len(path.read_bytes()) == KEY_BYTES
    assert load_boundary_key(path) == key
    assert repr(key) == "Secret(<redacted>)"


def test_an_unsafe_or_damaged_key_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "prompt.key"
    load_boundary_key(path)
    path.chmod(0o644)
    with pytest.raises(BoundaryKeyError, match="owner only"):
        load_boundary_key(path)
    path.chmod(0o600)
    path.write_bytes(b"short")
    with pytest.raises(BoundaryKeyError, match="delete it"):
        load_boundary_key(path)


def test_the_key_never_reaches_traces_or_the_raw_log(tmp_path: Path, skill: Skill) -> None:
    key = load_boundary_key(tmp_path / "prompt.key")
    fake = FakeOllama(answers=['{"label": "personal"}'])
    brain = Brain.open(tmp_path / "state.db")
    model = ModelClient(
        make_backend(model_config(fake, name=fake.name)),
        max_retries=2,
        boundary_key=key,
        brain=brain,
        traces=TraceWriter(tmp_path / "traces"),
    )
    with brain.run("yahoo-triage", dry_run=True) as run:
        model.decide(run, skill, EMAIL, item_ref="m:1")
    raw = bytes.fromhex(key.reveal())
    records = [(tmp_path / "traces" / f"{run.id}.jsonl").read_bytes()]
    records += [
        json.dumps(dict(row)).encode() for row in brain.conn.execute("SELECT * FROM raw_log")
    ]
    brain.close()
    for record in records:
        assert key.reveal().encode() not in record
        assert key.reveal().upper().encode() not in record
        assert raw not in record
