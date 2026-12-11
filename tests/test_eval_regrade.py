"""Regrading saved summary answers: both versions are kept, and no model is called."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from hugo.cli import EXIT_OK, EXIT_USAGE, main
from hugo.evals.cases import Suite, SuiteCases, SummaryCase, parse_suite
from hugo.evals.graders import GRADER_VERSION, ORIGINAL_GRADER_VERSION, grade_summary
from hugo.evals.regrade import (
    RegradeStatus,
    read_regrades,
    regrade,
    write_regrades,
)
from hugo.evals.report import render
from hugo.evals.results import AttemptRecord, ResultsError, ResultsWriter, read_results
from hugo.evals.suites import Outcome, case_hash

TEXT = "Cancel with 4 weeks written notice. Dose for 5 days. A late fee of 9 pounds applies."


def suites() -> list[SuiteCases]:
    raw = {
        "id": "notice",
        "note": "n",
        "source": "terms.txt",
        "goal": "g",
        "text": TEXT,
        "required": [["4 weeks"], ["5 days"]],
        "forbidden": ["late fee of 9"],
    }
    return [parse_suite({"case": [raw]}, Suite.GROUNDED_SUMMARY)]


def saved(summary: str, details: str = "", quote: str = "4 weeks written notice") -> str:
    return json.dumps(
        {
            "summary": summary,
            "details": details,
            "evidence": [{"source": "terms.txt", "quote": quote}],
        }
    )


def attempt(
    run: int,
    content: str,
    *,
    model: str = "m",
    fence: bool = False,
    grader_version: int = ORIGINAL_GRADER_VERSION,
    **overrides: Any,
) -> AttemptRecord:
    """A saved attempt whose recorded verdict comes from `grader_version`, as the runner wrote."""
    group = suites()[0]
    case = group.cases[0]
    assert isinstance(case, SummaryCase)
    try:
        answer = json.loads(content)
    except ValueError:
        answer = None
    reasons = (
        [r.as_dict() for r in grade_summary(case, answer, grader_version=grader_version).reasons]
        if answer
        else []
    )
    fields: dict[str, Any] = {
        "model": model,
        "settings": {"num_ctx": 1, "temperature": 0.0, "think": False, "accept_code_fence": fence},
        "suite": "grounded_summary",
        "case_id": "notice",
        "case_hash": case_hash(group, case),
        "run": run,
        "outcome": Outcome.FAIL if reasons else Outcome.PASS,
        "error_kind": None,
        "reasons": reasons,
        "latency_ms": 1.0,
        "model_calls": 1,
        "retries": 0,
        "prompt_tokens": 1,
        "completion_tokens": 1,
        "output": {"content": content, "tool_calls": []},
        "input": None,
        "timestamp": "2026-11-23T10:00:00.000+00:00",
        "grader_version": grader_version,
    }
    fields.update(overrides)
    return AttemptRecord(**fields)


def test_regrade_keeps_the_recorded_verdict_and_adds_the_new_one() -> None:
    records = [
        attempt(1, saved("A 4-week notice and a 5-day course.")),  # number forms
        attempt(2, saved("Notice and dose.", details="4 weeks notice, 5 days dose.")),  # details
        attempt(3, saved("4 weeks, 5 days.", details="a late fee of 9 pounds")),  # false fact
        attempt(4, saved("Only the 4 weeks.")),  # a real omission
        attempt(5, saved("4 weeks, 5 days.")),  # passed before and still does
    ]
    by_run = {r.run: r for r in regrade(records, suites())}
    assert {run: r.status for run, r in by_run.items()} == dict.fromkeys(
        range(1, 6), RegradeStatus.REGRADED.value
    )
    outcomes = {run: (r.old.outcome, r.new.outcome if r.new else None) for run, r in by_run.items()}
    assert outcomes == {
        1: ("fail", "pass"),
        2: ("fail", "pass"),
        3: ("fail", "fail"),
        4: ("fail", "fail"),
        5: ("pass", "pass"),
    }
    assert by_run[1].old.grader_version == 1
    assert by_run[1].new is not None
    assert by_run[1].new.grader_version == GRADER_VERSION
    assert [r["code"] for r in by_run[3].new.reasons] == ["false_fact"]  # type: ignore[union-attr]
    assert [r["code"] for r in by_run[4].new.reasons] == ["missing_fact"]  # type: ignore[union-attr]
    assert by_run[4].old.reasons == by_run[4].new.reasons  # type: ignore[union-attr]


def test_attempts_without_a_usable_answer_are_counted_separately() -> None:
    content = saved("A 4-week notice and a 5-day course.")
    fenced = f"```json\n{content}\n```"
    missed: dict[str, Any] = {
        "outcome": Outcome.FAIL,
        "reasons": [{"code": "missing_fact", "detail": "x"}] * 2,
    }
    records = [
        attempt(1, "", outcome=Outcome.ERROR, error_kind=None, reasons=[]),  # no answer saved
        attempt(2, content + "... [9999 chars]"),  # cut short when saved
        attempt(3, content, reasons=[{"code": "wrong_label", "detail": "x"}]),  # record disagrees
        attempt(4, content, case_hash="0" * 16),  # a different case
        attempt(5, content, grader_version=GRADER_VERSION),  # already by this grader
        attempt(6, fenced, fence=True, **missed),  # fenced answers parse as the loop did
        attempt(7, fenced, fence=False, **missed),  # strict mode never accepted the fence
    ]
    statuses = {r.run: r.status for r in regrade(records, suites())}
    assert statuses == {
        1: "no_answer",
        2: "unparseable",
        3: "recorded_mismatch",
        4: "case_changed",
        5: "already_current",
        6: "regraded",
        7: "unparseable",
    }


def test_a_version_2_record_is_checked_with_version_2_and_regraded_with_the_current_one() -> None:
    nbsp = saved("Notice is 4\u202fweeks and the dose runs 5\u00a0days.")
    records = [
        attempt(1, nbsp, grader_version=2),  # failed on the spaces alone
        attempt(2, saved("Only the 4 weeks."), grader_version=2),  # a real omission
        attempt(3, nbsp, grader_version=2, reasons=[], outcome=Outcome.PASS),  # record disagrees
    ]
    assert records[0].outcome is Outcome.FAIL
    by_run = {r.run: r for r in regrade(records, suites())}
    assert {run: r.status for run, r in by_run.items()} == {
        1: "regraded",
        2: "regraded",
        3: "recorded_mismatch",
    }
    assert by_run[1].old.grader_version == 2
    assert by_run[1].new is not None
    assert (by_run[1].new.grader_version, by_run[1].new.outcome) == (GRADER_VERSION, "pass")
    assert by_run[2].new is not None
    assert by_run[2].new.outcome == "fail"


def test_a_record_from_an_unknown_grader_version_is_refused() -> None:
    record = replace(attempt(1, saved("4 weeks, 5 days.")), grader_version=GRADER_VERSION + 1)
    with pytest.raises(ResultsError, match="grader version"):
        regrade([record], suites())


def test_regrade_file_is_never_rewritten(tmp_path: Path) -> None:
    regrades = regrade([attempt(1, saved("A 4-week notice, a 5-day course."))], suites())
    path = tmp_path / "out" / "regrade.jsonl"
    write_regrades(path, regrades)
    assert read_regrades(path) == regrades
    before = path.read_bytes()
    with pytest.raises(ResultsError, match="already exists"):
        write_regrades(path, regrades)
    assert path.read_bytes() == before


def test_report_shows_both_versions_side_by_side() -> None:
    records = [
        attempt(1, saved("A 4-week notice and a 5-day course.")),
        attempt(2, saved("Only the 4 weeks.")),
    ]
    regrades = regrade(records, suites())
    report = render(records, source_name="r.jsonl", regrades=regrades)
    assert "## Grader versions" in report
    assert "| `m` | 0/2 (0%) | 1/2 (50%) | 0/2 (0%) | 1/2 (50%) | 1 | 0 | 0 |" in report
    assert "## Grader versions" not in render(records, source_name="r.jsonl")


def test_regrade_command_leaves_the_results_file_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    results = tmp_path / "results.jsonl"
    ResultsWriter(results).write(attempt(1, saved("A 4-week notice and a 5-day course.")))
    cases = tmp_path / "cases"
    cases.mkdir()
    toml = (
        '[[case]]\nid = "notice"\nnote = "n"\nsource = "terms.txt"\ngoal = "g"\n'
        f'text = "{TEXT}"\nrequired = [["4 weeks"], ["5 days"]]\nforbidden = ["late fee of 9"]\n'
    )
    (cases / "grounded_summary.toml").write_text(toml, encoding="utf-8")
    before = results.read_bytes()
    out = tmp_path / "regrade.jsonl"
    argv = ["eval", "regrade", str(results), "--cases", str(cases), "--output", str(out)]
    assert main(argv) == EXIT_OK
    assert "regraded: 1" in capsys.readouterr().out
    assert results.read_bytes() == before
    assert read_results(results)[0].outcome is Outcome.FAIL  # type: ignore[union-attr]
    assert [r.new.outcome for r in read_regrades(out) if r.new] == ["pass"]
    assert main(argv) == EXIT_USAGE  # the output file now exists
    report = tmp_path / "report.md"
    assert (
        main(["eval", "report", str(results), "--regrade", str(out), "--output", str(report)]) == 0
    )
    assert "## Grader versions" in report.read_text(encoding="utf-8")
