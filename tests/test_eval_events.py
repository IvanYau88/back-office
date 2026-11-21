from datetime import UTC, datetime
from pathlib import Path

import pytest

from back_office.cli import EXIT_OK, EXIT_USAGE, main
from back_office.evals.events import EventsError, load_events
from back_office.evals.report import render
from back_office.evals.results import ResultsWriter
from back_office.evals.suites import Outcome
from tests.test_eval_report import attempt, model

EVENTS = """
[[event]]
kind = "browser"
label = "real browser, other work"
start = 2026-11-21T01:25:00Z
end = 2026-11-21T01:26:00Z

[[event]]
kind = "sleep"
label = "PC asleep"
start = 2026-11-20T19:28:00Z
end = 2026-11-21T01:08:00Z
"""


def write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "events.toml"
    path.write_text(body)
    return path


def test_load_events_sorts_and_normalises_to_utc(tmp_path: Path) -> None:
    events = load_events(write(tmp_path, EVENTS))
    assert [e.kind for e in events] == ["sleep", "browser"]
    assert events[0].start == datetime(2026, 11, 20, 19, 28, tzinfo=UTC)
    local = write(
        tmp_path,
        '[[event]]\nkind = "k"\nlabel = "l"\n'
        'start = "2026-11-21T19:25:00-06:00"\nend = "2026-11-21T19:26:00-06:00"\n',
    )
    assert load_events(local)[0].start == datetime(2026, 11, 22, 1, 25, tzinfo=UTC)


@pytest.mark.parametrize(
    ("body", "match"),
    [
        ("", "no \\[\\[event\\]\\]"),
        ("x = 1\n", "unknown keys"),
        ('[[event]]\nkind = "k"\n', "must set exactly"),
        (
            '[[event]]\nkind = ""\nlabel = "l"\nstart = 2026-11-21T01:00:00Z\n'
            "end = 2026-11-21T02:00:00Z\n",
            "kind",
        ),
        (
            '[[event]]\nkind = "k"\nlabel = "l"\nstart = 2026-11-21T01:00:00\n'
            "end = 2026-11-21T02:00:00\n",
            "UTC offset",
        ),
        (
            '[[event]]\nkind = "k"\nlabel = "l"\nstart = "soon"\nend = "later"\n',
            "UTC offset",
        ),
        (
            '[[event]]\nkind = "k"\nlabel = "l"\nstart = 2026-11-21T02:00:00Z\n'
            "end = 2026-11-21T01:00:00Z\n",
            "end must be after",
        ),
        ("[[event\n", "invalid TOML"),
    ],
)
def test_bad_events_files_are_rejected(tmp_path: Path, body: str, match: str) -> None:
    with pytest.raises(EventsError, match=match):
        load_events(write(tmp_path, body))


def test_missing_events_file(tmp_path: Path) -> None:
    with pytest.raises(EventsError, match="cannot read"):
        load_events(tmp_path / "nope.toml")


def test_report_flags_attempts_whose_span_overlaps_an_event(tmp_path: Path) -> None:
    # A run ends at 01:25:30 after 20 s, so it ran 01:25:10 to 01:25:30: inside the browser window.
    inside = attempt("m", "tool_calling", "inside", 1, Outcome.PASS, latency=20_000)
    inside = type(inside)(**{**inside.__dict__, "timestamp": "2026-11-21T01:25:30.000+00:00"})
    # This one ends just before the window opens, so it does not overlap.
    before = type(inside)(
        **{
            **inside.__dict__,
            "case_id": "before",
            "timestamp": "2026-11-21T01:24:59.000+00:00",
            "latency_ms": 5_000.0,
        }
    )
    # This one is slow and straddles the end of the window.
    straddle = type(inside)(
        **{
            **inside.__dict__,
            "case_id": "straddle",
            "timestamp": "2026-11-21T01:27:00.000+00:00",
            "latency_ms": 90_000.0,
        }
    )
    other = type(inside)(**{**inside.__dict__, "model": "n", "case_id": "other"})
    text = render(
        [model("m"), model("n"), inside, before, straddle, other],
        source_name="r.jsonl",
        events=load_events(write(tmp_path, EVENTS)),
    )
    assert "## Disturbances during the run" in text
    assert (
        "| browser | 2026-11-21 01:25:00 to 2026-11-21 01:26:00 | real browser, other work | 3 |"
        in text
    )
    assert "| sleep | 2026-11-20 19:28:00 to 2026-11-21 01:08:00 | PC asleep | 0 |" in text
    assert "- `m` tool_calling/inside run 1: pass, 20.0 s, 01:25:10 to 01:25:30 UTC" in text
    assert "- `m` tool_calling/straddle run 1: pass, 90.0 s" in text
    assert "tool_calling/before" not in text.split("Flagged attempts:")[1]
    assert "| `m` | 3 | 2 | 20.0 s | 5.0 s |" in text


def test_report_says_when_nothing_overlaps(tmp_path: Path) -> None:
    quiet = attempt("m", "tool_calling", "c", 1, Outcome.PASS)
    text = render(
        [model("m"), quiet], source_name="r.jsonl", events=load_events(write(tmp_path, EVENTS))
    )
    assert "No attempt overlaps any event." in text
    assert "Disturbances" not in render([model("m"), quiet], source_name="r.jsonl")


def test_report_command_takes_an_events_file(tmp_path: Path) -> None:
    results = tmp_path / "results.jsonl"
    ResultsWriter(results).write_all(
        [model("m"), attempt("m", "tool_calling", "c", 1, Outcome.PASS)]
    )
    output = tmp_path / "report.md"
    events = write(tmp_path, EVENTS)
    assert (
        main(["eval", "report", str(results), "--events", str(events), "--output", str(output)])
        == EXIT_OK
    )
    assert "## Disturbances during the run" in output.read_text()
    missing = ["eval", "report", str(results), "--events", str(tmp_path / "x.toml")]
    assert main(missing) == EXIT_USAGE


def test_committed_events_file_loads() -> None:
    path = Path(__file__).resolve().parent.parent / "docs" / "evals" / "2026-11-20-events.toml"
    events = load_events(path)
    assert events[0].kind == "sleep"
    assert events[0].start == datetime(2026, 11, 20, 19, 28, tzinfo=UTC)
    assert events[0].end == datetime(2026, 11, 21, 1, 8, tzinfo=UTC)
