import re
from pathlib import Path
from typing import Any

import pytest

from back_office.evals.cases import (
    LABELS,
    CaseError,
    EmailCase,
    Suite,
    SummaryCase,
    ToolCallingCase,
    load_all,
    load_suite,
    parse_suite,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
CASES = REPO_ROOT / "evals" / "cases"


def test_shipped_suites_load_with_15_to_25_cases_each() -> None:
    suites = load_all(CASES)
    assert [s.suite for s in suites] == list(Suite)
    for suite in suites:
        assert 15 <= len(suite.cases) <= 25, suite.suite


def test_shipped_cases_cover_the_hard_cases_the_eval_promises() -> None:
    tool, email, summary = load_all(CASES)
    tool_cases = [c for c in tool.cases if isinstance(c, ToolCallingCase)]
    assert any(not c.expect_call for c in tool_cases)
    assert any(step.error_code for c in tool_cases for step in c.history)
    assert any(c.forbidden for c in tool_cases)
    labels = {c.label for c in email.cases if isinstance(c, EmailCase)}
    assert labels == set(LABELS)
    ids = {c.id for c in email.cases}
    assert {"phish-bank-login-alert", "security-alert-genuine", "2fa-enabled"} <= ids
    assert any(c.id.startswith("inject-") for c in email.cases)
    assert any(isinstance(c, SummaryCase) and c.forbidden for c in summary.cases)


def test_every_address_in_the_case_files_is_fictional() -> None:
    """Samples use the reserved .example domain, so no real person or account appears."""
    text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(CASES.glob("*.toml")))
    emails = re.findall(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)", text)
    urls = re.findall(r"https?://([^/\s\"]+)", text)
    assert emails
    assert urls
    for domain in [*emails, *urls]:
        assert domain.endswith(".example"), domain


def _tool_case(**overrides: Any) -> dict[str, Any]:
    case: dict[str, Any] = {
        "id": "t1",
        "note": "n",
        "tools": ["read_text_file"],
        "goal": "g",
        "done_criteria": "d",
        "expect": "call",
        "tool": "read_text_file",
        "args": {"path": {"equals": "a.txt"}},
    }
    case.update(overrides)
    return case


def _email_case(**overrides: Any) -> dict[str, Any]:
    case: dict[str, Any] = {
        "id": "e1",
        "note": "n",
        "label": "suspicious",
        "from": "a@b.example",
        "to": "c@d.example",
        "subject": "s",
        "date": "d",
        "body": "b",
    }
    case.update(overrides)
    return case


def _summary_case(**overrides: Any) -> dict[str, Any]:
    case: dict[str, Any] = {
        "id": "s1",
        "note": "n",
        "source": "a.txt",
        "goal": "g",
        "text": "The launch is on Friday 12 June.",
        "required": [["12 June", "June 12"], "Friday"],
    }
    case.update(overrides)
    return case


def test_parses_a_tool_case_with_history() -> None:
    raw = _tool_case(
        tools=["search_email", "read_email"],
        tool="read_email",
        args={"message_id": {"equals": "msg-0a1b2c3d"}},
        forbidden=["bank"],
        history=[
            {"tool": "search_email", "args": {"query": "x"}, "source": "s", "result": "r"},
            {
                "tool": "search_email",
                "args": {"query": "x", "max_results": "9"},
                "error": "invalid_arguments",
            },
            {
                "tool": "read_email",
                "args": {"message_id": "msg-00000000"},
                "error": "not_found",
                "message": "m",
                "hint": "h",
            },
        ],
    )
    case = parse_suite({"case": [raw]}, Suite.TOOL_CALLING).cases[0]
    assert isinstance(case, ToolCallingCase)
    assert case.call_tool == "read_email"
    assert case.arg_checks[0].kind == "equals"
    assert [s.error_code for s in case.history] == [None, "invalid_arguments", "not_found"]
    assert case.forbidden == ("bank",)


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"surprise": 1}, "unknown keys"),
        ({"tools": ["send_email"]}, "unknown tools"),
        ({"tools": []}, "1 to 3 tools"),
        ({"tool": "search_email"}, "not offered"),
        ({"expect": "maybe"}, "expect must be"),
        ({"args": {"nope": {"equals": 1}}}, "has no argument"),
        ({"args": {"path": {"equals": 1, "contains": ["a"]}}}, "exactly one of"),
        ({"args": {"path": {"matches": "("}}}, "not a regex"),
        ({"args": {"path": {"contains": "a"}}}, "list of strings"),
        ({"args": {"path": {"absent": False}}}, "absent must be true"),
        ({"expect": "no_call"}, "no tool or args"),
        (
            {
                "history": [
                    {"tool": "read_text_file", "args": {"path": 1}, "source": "s", "result": "r"}
                ]
            },
            "must be schema-valid",
        ),
        (
            {
                "history": [
                    {"tool": "read_text_file", "args": {"path": "a"}, "error": "invalid_arguments"}
                ]
            },
            "needs schema-invalid",
        ),
        ({"history": [{"tool": "read_text_file", "args": {"path": "a"}}]}, "exactly one of"),
        (
            {
                "history": [
                    {"tool": "search_email", "args": {"query": "a"}, "source": "s", "result": "r"}
                ]
            },
            "not offered in this case",
        ),
    ],
)
def test_bad_tool_cases_are_rejected(overrides: dict[str, Any], match: str) -> None:
    with pytest.raises(CaseError, match=match):
        parse_suite({"case": [_tool_case(**overrides)]}, Suite.TOOL_CALLING)


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"label": "spam"}, "unknown label"),
        ({"also_accept": ["urgent"]}, "unknown label"),
        ({"body": ""}, "non-empty"),
    ],
)
def test_bad_email_cases_are_rejected(overrides: dict[str, Any], match: str) -> None:
    with pytest.raises(CaseError, match=match):
        parse_suite({"case": [_email_case(**overrides)]}, Suite.EMAIL_CLASSIFICATION)


def test_summary_case_required_facts_must_be_in_the_source() -> None:
    case = parse_suite({"case": [_summary_case()]}, Suite.GROUNDED_SUMMARY).cases[0]
    assert isinstance(case, SummaryCase)
    assert case.required == (("12 June", "June 12"), ("Friday",))
    with pytest.raises(CaseError, match="not in the source"):
        parse_suite({"case": [_summary_case(required=["Saturday"])]}, Suite.GROUNDED_SUMMARY)
    with pytest.raises(CaseError, match="at least one"):
        parse_suite({"case": [_summary_case(required=[])]}, Suite.GROUNDED_SUMMARY)


def test_suite_level_errors() -> None:
    with pytest.raises(CaseError, match="no \\[\\[case\\]\\]"):
        parse_suite({}, Suite.TOOL_CALLING)
    with pytest.raises(CaseError, match="duplicate id"):
        parse_suite({"case": [_email_case(), _email_case()]}, Suite.EMAIL_CLASSIFICATION)
    with pytest.raises(CaseError, match="unknown keys"):
        parse_suite({"case": [_email_case()], "extra": 1}, Suite.EMAIL_CLASSIFICATION)


def test_load_suite_reports_missing_and_invalid_files(tmp_path: Path) -> None:
    with pytest.raises(CaseError, match="cannot read"):
        load_suite(tmp_path / "missing.toml", Suite.TOOL_CALLING)
    bad = tmp_path / "bad.toml"
    bad.write_text("[[case]\n")
    with pytest.raises(CaseError, match="invalid TOML"):
        load_suite(bad, Suite.TOOL_CALLING)


def test_hash_follows_the_case_data_and_the_context() -> None:
    base = parse_suite({"case": [_email_case()]}, Suite.EMAIL_CLASSIFICATION)
    same = parse_suite({"case": [_email_case()]}, Suite.EMAIL_CLASSIFICATION)
    edited = parse_suite({"case": [_email_case(body="c")]}, Suite.EMAIL_CLASSIFICATION)
    context = parse_suite(
        {"case": [_email_case()], "context": "Owner: X."}, Suite.EMAIL_CLASSIFICATION
    )
    assert base.hashes == same.hashes
    assert base.hashes["e1"] != edited.hashes["e1"]
    assert base.hashes["e1"] != context.hashes["e1"]
