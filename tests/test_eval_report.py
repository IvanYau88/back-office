from pathlib import Path
from typing import Any

import pytest

from back_office.cli import EXIT_OK, EXIT_USAGE, main
from back_office.evals.report import pick_failures, render
from back_office.evals.results import AttemptRecord, ModelRecord, Record, ResultsWriter
from back_office.evals.suites import ErrorKind, Outcome

SETTINGS = {"num_ctx": 8192, "temperature": 0.6, "think": True}


def model(name: str, *, vram: int = 100, skipped: str = "") -> ModelRecord:
    return ModelRecord(
        model=name,
        settings=SETTINGS,
        ollama_version="0.40.16",
        family="fam",
        parameter_size="14B",
        quantization="Q4_K_M",
        license="Apache License Version 2.0",
        capabilities=["tools"],
        disk_bytes=9_000_000_000,
        loaded_bytes=100 if not skipped else 0,
        vram_bytes=vram if not skipped else 0,
        load_ms=2500.0,
        skipped=skipped,
        timestamp="2026-11-20T10:00:00.000+00:00",
    )


def attempt(
    name: str,
    suite: str,
    case: str,
    run: int,
    outcome: Outcome,
    *,
    error: ErrorKind | None = None,
    latency: float = 1000.0,
) -> AttemptRecord:
    failed = outcome is not Outcome.PASS
    return AttemptRecord(
        model=name,
        settings=SETTINGS,
        suite=suite,
        case_id=case,
        case_hash="h",
        run=run,
        outcome=outcome,
        error_kind=error,
        reasons=[{"code": "wrong_label", "detail": "got 'a' | expected 'b'"}] if failed else [],
        latency_ms=latency,
        model_calls=1,
        retries=0,
        prompt_tokens=10,
        completion_tokens=5,
        output={"content": '{"label": "a"}', "tool_calls": []},
        input={"messages": [{"role": "user", "content": f"email for {case}"}], "tools": []}
        if failed
        else None,
        timestamp=f"2026-11-20T10:{run:02d}:00.000+00:00",
    )


def records() -> list[Record]:
    out: list[Record] = [
        model("strong"),
        model("weak", vram=60),
        model("broken", skipped="no tools"),
    ]
    for run in range(1, 4):
        for i in range(10):
            out.append(attempt("strong", "email_classification", f"e{i}", run, Outcome.PASS))
            weak = Outcome.PASS if i < 3 else Outcome.FAIL
            out.append(attempt("weak", "email_classification", f"e{i}", run, weak, latency=3000))
        out.append(attempt("strong", "tool_calling", "t1", run, Outcome.PASS, latency=500))
        out.append(
            attempt(
                "weak",
                "tool_calling",
                "t1",
                run,
                Outcome.ERROR,
                error=ErrorKind.TIMEOUT,
                latency=300_000,
            )
        )
    return out


def test_report_has_every_section_and_the_numbers() -> None:
    text = render(records(), source_name="results.jsonl", notes="## Recommendation\n\nUse strong.")
    for heading in (
        "## Recommendation",
        "## Models",
        "## Email classification",
        "## Tool calling",
        "## All suites",
        "## Paired comparison of the top two models",
        "## Per case",
        "## Why attempts did not pass",
        "## Raw failures",
    ):
        assert heading in text
    assert "| `strong` | 10 | 3 | 100% (89%-100%) | 100% (k=3) | 0 |" in text
    assert "| `weak` | 10 | 3 | 30% (17%-48%) | 30% (k=3) | 21 |" in text
    # The timeout is an error, not a wrong answer, and not part of the latency figures.
    assert "| `weak` | 1 | 3 | 0% (0%-56%) | 0% (k=3) | 0 | 0 | 3 | 0 | 0 | 0 | n/a | n/a |" in text
    assert "| no (60%) |" in text
    assert "- `broken` was not evaluated: no tools." in text
    assert "`strong` is ahead by 70 pts, and the gap is bigger than the noise." in text
    assert "| e5 | 3/3 | 0/3 |" in text
    assert "| t1 | 3/3 | 0/3 e3 |" in text
    assert "got 'a' \\| expected 'b'" in text  # table-safe
    assert "\u2013" not in text  # no en dash
    assert "\u2014" not in text  # no em dash
    assert render(records(), source_name="results.jsonl") == render(
        records(), source_name="results.jsonl"
    )


def test_raw_failures_show_input_output_and_reason_capped_at_five() -> None:
    text = render(records(), source_name="r.jsonl")
    weak = text.split("### `weak`", 1)[1]
    assert weak.count("#### ") == 5
    assert "email for e3" in weak
    assert '{"label": "a"}' in weak
    assert "error (timeout)" in weak
    strong = text.split("### `strong`", 1)[1].split("### `weak`", 1)[0]
    assert "No failures." in strong


def test_pick_failures_takes_suites_in_turn_one_per_case() -> None:
    failing = [a for a in records() if isinstance(a, AttemptRecord) and a.model == "weak"]
    picked = pick_failures(failing, ["tool_calling", "email_classification"], 3)
    assert [(a.suite, a.case_id) for a in picked] == [
        ("tool_calling", "t1"),
        ("email_classification", "e3"),
        ("email_classification", "e4"),
    ]


def test_a_single_model_has_no_paired_comparison() -> None:
    only_strong = [r for r in records() if r.model == "strong"]
    text = render(only_strong, source_name="r.jsonl")
    assert "Fewer than two models were evaluated." in text


def test_report_command_writes_a_file_with_notes(tmp_path: Path) -> None:
    results = tmp_path / "results.jsonl"
    ResultsWriter(results).write_all(records())
    notes = tmp_path / "notes.md"
    notes.write_text("Synthetic email samples.\n")
    output = tmp_path / "out" / "report.md"
    code = main(["eval", "report", str(results), "--notes", str(notes), "--output", str(output)])
    assert code == EXIT_OK
    text = output.read_text()
    assert "Synthetic email samples." in text
    assert "from `results.jsonl`" in text


def test_report_command_to_stdout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    results = tmp_path / "results.jsonl"
    ResultsWriter(results).write_all(records())
    assert main(["eval", "report", str(results)]) == EXIT_OK
    assert capsys.readouterr().out.startswith("# Model eval report")


@pytest.mark.parametrize(
    "argv",
    [
        ["eval", "report", "missing.jsonl"],
        ["eval", "run", "--runs", "0"],
        ["eval", "run", "--model", "not-a-candidate"],
        ["eval", "run", "--cases", "nowhere"],
    ],
)
def test_eval_usage_errors(
    argv: list[str], tmp_path: Path, monkeypatch: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = Path(__file__).resolve().parent.parent
    monkeypatch.chdir(repo)
    full = [a if a != "missing.jsonl" else str(tmp_path / a) for a in argv]
    if full[1] == "run":
        full += ["--results", str(tmp_path / "r.jsonl")]
    assert main(full) == EXIT_USAGE
    assert capsys.readouterr().err.startswith("error:")


def test_models_that_share_no_cases_cannot_be_paired() -> None:
    mixed: list[Record] = [
        model("a"),
        model("b"),
        attempt("a", "tool_calling", "only-a", 1, Outcome.PASS),
        attempt("b", "tool_calling", "only-b", 1, Outcome.PASS),
    ]
    text = render(mixed, source_name="r.jsonl")
    assert "`a` and `b` share no cases, so they cannot be paired." in text


def test_chosen_pairs_are_added_after_the_top_two() -> None:
    text = render(records(), source_name="r.jsonl", compare=[("weak", "strong")])
    assert "## Paired comparison of the top two models" in text
    assert "## Paired comparison: weak and strong" in text
    chosen = text.split("## Paired comparison: weak and strong", 1)[1]
    assert "`weak` (A) and `strong` (B) were chosen for this comparison." in chosen
    assert "`strong` is ahead by 70 pts" in chosen
    with pytest.raises(ValueError, match="without results"):
        render(records(), source_name="r.jsonl", compare=[("weak", "nobody")])


def test_report_command_compare_option(tmp_path: Path) -> None:
    results = tmp_path / "results.jsonl"
    ResultsWriter(results).write_all(records())
    out = tmp_path / "r.md"
    base = ["eval", "report", str(results), "--output", str(out)]
    assert main([*base, "--compare", "weak", "strong"]) == EXIT_OK
    assert "Paired comparison: weak and strong" in out.read_text()
    assert main([*base, "--compare", "weak", "nobody"]) == EXIT_USAGE
