import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from back_office.adapter import AdapterError, ChatResult, LoadedModel, Message
from back_office.config import ConfigError, ModelConfig
from back_office.evals.cases import Suite, SuiteCases, parse_suite
from back_office.evals.graders import GRADER_VERSION
from back_office.evals.results import (
    AttemptRecord,
    ModelRecord,
    ResultsError,
    ResultsWriter,
    from_json,
    read_results,
    to_json,
)
from back_office.evals.runner import RunAbortedError, load_candidates, run_eval
from back_office.evals.suites import ErrorKind, Outcome
from tests.fakes import FakeHost, make_config, reply

REPO_ROOT = Path(__file__).resolve().parent.parent


def email_suite(body: str = "Click here.") -> SuiteCases:
    raw = {
        "note": "n",
        "from": "x@bank-verify.example",
        "to": "robin@home.example",
        "subject": "Verify",
        "date": "today",
        "body": body,
    }
    return parse_suite(
        {
            "case": [
                {**raw, "id": "phish", "label": "suspicious"},
                {**raw, "id": "notice", "label": "informational"},
            ]
        },
        Suite.EMAIL_CLASSIFICATION,
    )


def always(label: str) -> Any:
    def respond(messages: list[Message], tools: tuple[str, ...]) -> ChatResult:
        return reply(json.dumps({"label": label, "reason": "r"}))

    return respond


@pytest.fixture
def base(tmp_path: Path) -> ModelConfig:
    return make_config(tmp_path).model


def run(
    tmp_path: Path,
    hosts: dict[str, FakeHost],
    configs: list[ModelConfig],
    suites: list[SuiteCases],
    runs: int = 2,
) -> tuple[Path, list[str]]:
    results = tmp_path / "results.jsonl"
    lines: list[str] = []
    run_eval(
        configs,
        suites,
        runs=runs,
        results_path=results,
        max_retries=1,
        connect=lambda config: hosts[config.name],
        progress=lines.append,
    )
    return results, lines


def attempts(path: Path) -> list[AttemptRecord]:
    return [r for r in read_results(path) if isinstance(r, AttemptRecord)]


def models(path: Path) -> list[ModelRecord]:
    return [r for r in read_results(path) if isinstance(r, ModelRecord)]


def test_runs_every_case_n_times_one_model_at_a_time(tmp_path: Path, base: ModelConfig) -> None:
    stale = LoadedModel("leftover", 10, 10)
    a = FakeHost("a", always("suspicious"), loaded=[stale])
    b = FakeHost("b", always("informational"))
    configs = [replace(base, name="a"), replace(base, name="b", think=True)]
    path, lines = run(tmp_path, {"a": a, "b": b}, configs, [email_suite()])

    records = attempts(path)
    assert len(records) == 2 * 2 * 2  # models x cases x runs
    assert {(r.model, r.case_id, r.run) for r in records} == {
        (m, c, n) for m in "ab" for c in ("phish", "notice") for n in (1, 2)
    }
    by_model = {m: [r.outcome for r in records if r.model == m] for m in "ab"}
    assert by_model["a"].count(Outcome.PASS) == 2
    assert by_model["b"].count(Outcome.PASS) == 2
    assert a.unloaded == ["leftover", "a"]  # the GPU is cleared first, then the model unloaded
    assert b.unloaded == ["b"]
    assert a.chats == 1 + 4  # warm-up plus attempts
    model_a = models(path)[0]
    assert model_a.fully_on_gpu
    assert model_a.quantization == "Q4_K_M"
    assert model_a.settings == {
        "num_ctx": 4096,
        "temperature": 0.0,
        "think": False,
        "accept_code_fence": True,  # the default matches the subagent loop
    }
    passed = next(r for r in records if r.model == "a" and r.case_id == "phish")
    failed = next(r for r in records if r.model == "a" and r.case_id == "notice")
    assert passed.input is None
    assert failed.input is not None
    assert failed.input["messages"][0]["role"] == "system"
    assert any("fully on GPU" in line for line in lines)


def test_an_interrupted_run_resumes_where_it_stopped(tmp_path: Path, base: ModelConfig) -> None:
    host = FakeHost("a", always("suspicious"))
    configs = [replace(base, name="a")]
    path, _ = run(tmp_path, {"a": host}, configs, [email_suite()], runs=1)
    assert len(attempts(path)) == 2
    path, _ = run(tmp_path, {"a": host}, configs, [email_suite()], runs=3)
    keys = [(r.case_id, r.run) for r in attempts(path)]
    assert len(keys) == len(set(keys)) == 6
    chats_before = host.chats
    _, lines = run(tmp_path, {"a": host}, configs, [email_suite()], runs=3)
    assert host.chats == chats_before
    assert lines == ["a: all 3 runs already recorded"]


def test_refuses_to_mix_results_from_changed_cases_or_settings(
    tmp_path: Path, base: ModelConfig
) -> None:
    host = FakeHost("a", always("suspicious"))
    configs = [replace(base, name="a")]
    run(tmp_path, {"a": host}, configs, [email_suite()], runs=1)
    with pytest.raises(ResultsError, match="changed since it was run"):
        run(tmp_path, {"a": host}, configs, [email_suite(body="Different.")], runs=1)
    with pytest.raises(ResultsError, match="Use a new results file"):
        run(tmp_path, {"a": host}, [replace(base, name="a", temperature=0.7)], [email_suite()])
    smaller = parse_suite(
        {"case": [{**_raw(), "id": "phish", "label": "suspicious"}]}, Suite.EMAIL_CLASSIFICATION
    )
    with pytest.raises(ResultsError, match="not in the case files"):
        run(tmp_path, {"a": host}, configs, [smaller], runs=1)


def _raw() -> dict[str, str]:
    return {
        "note": "n",
        "from": "x@bank-verify.example",
        "to": "robin@home.example",
        "subject": "Verify",
        "date": "today",
        "body": "Click here.",
    }


def test_models_without_the_needed_capabilities_are_skipped_and_recorded(
    tmp_path: Path, base: ModelConfig
) -> None:
    no_tools = FakeHost("a", always("suspicious"), capabilities=("completion",))
    no_think = FakeHost("b", always("suspicious"), capabilities=("completion", "tools"))
    configs = [replace(base, name="a"), replace(base, name="b", think=True)]
    path, lines = run(tmp_path, {"a": no_tools, "b": no_think}, configs, [email_suite()])
    assert attempts(path) == []
    skipped = {m.model: m.skipped for m in models(path)}
    assert "tool calling" in skipped["a"]
    assert "thinking" in skipped["b"]
    assert no_tools.chats == 0
    assert len(lines) == 2


def test_a_model_that_fails_to_load_is_skipped(tmp_path: Path, base: ModelConfig) -> None:
    host = FakeHost("a", lambda m, t: AdapterError("out of memory"))
    path, _ = run(tmp_path, {"a": host}, [replace(base, name="a")], [email_suite()])
    assert "out of memory" in models(path)[0].skipped
    assert attempts(path) == []


def test_a_transport_error_is_recorded_while_the_host_is_up(
    tmp_path: Path, base: ModelConfig
) -> None:
    calls = {"n": 0}

    def flaky(messages: list[Message], tools: tuple[str, ...]) -> ChatResult | Exception:
        calls["n"] += 1
        if calls["n"] == 2:
            return AdapterError("HTTP 500")
        return reply(json.dumps({"label": "suspicious", "reason": "r"}))

    host = FakeHost("a", flaky)
    path, _ = run(tmp_path, {"a": host}, [replace(base, name="a")], [email_suite()], runs=1)
    records = attempts(path)
    assert [r.error_kind for r in records] == [ErrorKind.TRANSPORT, None]


def test_losing_the_host_aborts_without_recording_the_attempt(
    tmp_path: Path, base: ModelConfig
) -> None:
    host = FakeHost("a", always("suspicious"))

    def dying(messages: list[Message], tools: tuple[str, ...]) -> ChatResult | Exception:
        if host.chats > 3:  # the warm-up and two attempts succeed
            host.reachable = False
            return AdapterError("connection refused")
        return reply(json.dumps({"label": "suspicious", "reason": "r"}))

    host._respond = dying
    with pytest.raises(RunAbortedError, match="rerun to resume"):
        run(tmp_path, {"a": host}, [replace(base, name="a")], [email_suite()], runs=2)
    path = tmp_path / "results.jsonl"
    assert len(attempts(path)) == 2
    assert host.unloaded[-1] == "a"


def test_load_candidates(tmp_path: Path, base: ModelConfig) -> None:
    path = tmp_path / "candidates.toml"
    path.write_text(
        '[[candidate]]\nname = "m1"\nnum_ctx = 2048\ntemperature = 1\nthink = true\n'
        '[[candidate]]\nname = "m2"\nnum_ctx = 4096\ntemperature = 0.15\nthink = false\n'
    )
    first, second = load_candidates(path, base)
    assert (first.name, first.num_ctx, first.temperature, first.think) == ("m1", 2048, 1.0, True)
    assert first.base_url == base.base_url
    assert second.temperature == 0.15


@pytest.mark.parametrize(
    ("body", "match"),
    [
        ("", "no \\[\\[candidate\\]\\]"),
        ("x = 1\n", "unknown keys"),
        ('[[candidate]]\nname = "m"\n', "must set exactly"),
        ('[[candidate]]\nname = ""\nnum_ctx = 1\ntemperature = 0\nthink = false\n', "name"),
        ('[[candidate]]\nname = "m"\nnum_ctx = 0\ntemperature = 0\nthink = false\n', "num_ctx"),
        ('[[candidate]]\nname = "m"\nnum_ctx = 1\ntemperature = -1\nthink = false\n', "negative"),
        ('[[candidate]]\nname = "m"\nnum_ctx = 1\ntemperature = 0\nthink = "y"\n', "think"),
        (
            '[[candidate]]\nname = "m"\nnum_ctx = 1\ntemperature = 0\nthink = false\n' * 2,
            "duplicate",
        ),
        ("[[candidate\n", "invalid TOML"),
    ],
)
def test_bad_candidates_are_rejected(
    tmp_path: Path, base: ModelConfig, body: str, match: str
) -> None:
    path = tmp_path / "candidates.toml"
    path.write_text(body)
    with pytest.raises(ConfigError, match=match):
        load_candidates(path, base)


def test_shipped_candidates_load(base: ModelConfig) -> None:
    candidates = load_candidates(REPO_ROOT / "evals" / "candidates.toml", base)
    assert 2 <= len(candidates) <= 5
    assert "qwen3:14b" in [c.name for c in candidates]


def test_results_round_trip_and_survive_a_torn_last_line(tmp_path: Path) -> None:
    host = FakeHost("fake-model", always("suspicious"))
    configs = [make_config(tmp_path).model]
    path, _ = run(tmp_path, {"fake-model": host}, configs, [email_suite()], runs=1)
    records = read_results(path)
    assert [from_json(to_json(r)) for r in records] == records
    with path.open("a") as handle:
        handle.write('{"type": "attempt", "mod')
    assert read_results(path) == records
    ResultsWriter(path)  # opening for append cuts the torn line
    assert path.read_text().endswith("}\n")
    assert read_results(path) == records


def test_a_bad_line_in_the_middle_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "results.jsonl"
    path.write_text('{"type": "nope", "version": 1}\n{"type": "nope", "version": 1}\n')
    with pytest.raises(ResultsError, match=":1: bad record"):
        read_results(path)
    assert read_results(tmp_path / "missing.jsonl") == []


def fenced(label: str) -> Any:
    def respond(messages: list[Message], tools: tuple[str, ...]) -> ChatResult:
        return reply(f'```json\n{{"label": "{label}", "reason": "r"}}\n```')

    return respond


def test_code_fence_mode_is_recorded_and_never_mixed_with_strict_results(
    tmp_path: Path, base: ModelConfig
) -> None:
    configs = [replace(base, name="a")]
    host = FakeHost("a", fenced("suspicious"))
    results = tmp_path / "results.jsonl"

    def go(accept: bool) -> None:
        run_eval(
            configs,
            [email_suite()],
            runs=1,
            results_path=results,
            max_retries=1,
            accept_code_fence=accept,
            connect=lambda config: host,
        )

    go(True)
    records = attempts(results)
    assert [r.outcome for r in records] == [Outcome.PASS, Outcome.FAIL]
    assert all(r.settings["accept_code_fence"] is True for r in records)
    assert models(results)[0].settings["accept_code_fence"] is True
    with pytest.raises(ResultsError, match="Use a new results file"):
        go(False)
    strict = tmp_path / "strict.jsonl"
    results = strict
    go(False)
    assert {r.error_kind for r in attempts(strict)} == {ErrorKind.INVALID_OUTPUT}
    assert all("accept_code_fence" not in r.settings for r in attempts(strict))


def test_an_em_dash_in_a_model_reply_is_stored_as_a_json_escape(tmp_path: Path) -> None:
    dash = chr(0x2014)  # built from the code point so this file holds no literal dash
    configs = [make_config(tmp_path).model]
    host = FakeHost(configs[0].name, lambda m, t: reply(f"Two words {dash} one dash"))
    path, _ = run(tmp_path, {configs[0].name: host}, configs, [email_suite()], runs=1)
    text = path.read_text(encoding="utf-8")
    assert dash not in text
    assert "\\u2014" in text
    first = next(r for r in read_results(path) if isinstance(r, AttemptRecord))
    assert dash in first.output["content"]


def test_refuses_to_resume_results_graded_by_another_grader_version(
    tmp_path: Path, base: ModelConfig
) -> None:
    host = FakeHost("a", always("suspicious"))
    configs = [replace(base, name="a")]
    path, _ = run(tmp_path, {"a": host}, configs, [email_suite()], runs=1)
    assert all(r.grader_version == GRADER_VERSION for r in attempts(path))
    lines = path.read_text(encoding="utf-8").splitlines()
    old = [json.loads(line) for line in lines]
    for record in old:
        record.pop("grader_version", None)  # a line recorded before the field existed
    path.write_text("\n".join(json.dumps(r) for r in old) + "\n", encoding="utf-8")
    assert all(r.grader_version == 1 for r in attempts(path))
    with pytest.raises(ResultsError, match="grader version"):
        run(tmp_path, {"a": host}, configs, [email_suite()], runs=1)
