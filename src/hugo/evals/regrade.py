"""Regrade saved grounded-summary answers with a newer grader, without calling any model.

The results file is never touched. Each regraded attempt becomes one `RegradeRecord` in a
separate file, holding the verdict recorded in the results file next to the verdict of the
current grader, so a report can show both.

Only a graded answer can be regraded. An attempt that has no parseable saved answer (an error,
a tool call, or an output cut short when it was saved) is counted under its own status and keeps
its recorded outcome. The recorded verdict is also checked against the grader version that recorded
it, run again on the same saved answer; an attempt where they differ is counted separately, not
guessed at.
"""

import json
import os
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from hugo.adapter import ChatResult
from hugo.evals.cases import Suite, SuiteCases, SummaryCase
from hugo.evals.graders import GRADER_VERSION, GRADER_VERSIONS, grade_summary
from hugo.evals.results import AttemptRecord, Record, ResultsError
from hugo.evals.suites import Outcome, case_hash, parse_answer

REGRADE_FORMAT_VERSION = 1


class RegradeStatus(StrEnum):
    REGRADED = "regraded"
    NO_ANSWER = "no_answer"  # an error or a tool call: there was no graded answer
    UNPARSEABLE = "unparseable"  # saved output is cut short or does not parse
    RECORDED_MISMATCH = "recorded_mismatch"  # its own grader version disagrees with the record
    CASE_CHANGED = "case_changed"  # the case or its prompt is not the one that was run
    ALREADY_CURRENT = "already_current"  # recorded by the current grader, nothing to compare


@dataclass(frozen=True)
class Verdict:
    grader_version: int
    outcome: str
    reasons: list[dict[str, str]]


@dataclass(frozen=True)
class RegradeRecord:
    model: str
    suite: str
    case_id: str
    case_hash: str
    run: int
    status: str
    old: Verdict  # as recorded in the results file
    new: Verdict | None  # None unless status is "regraded"
    type: str = "regrade"
    version: int = REGRADE_FORMAT_VERSION

    @property
    def key(self) -> tuple[str, str, str, int]:
        return (self.model, self.suite, self.case_id, self.run)


def regrade(records: Sequence[Record], suites: Sequence[SuiteCases]) -> list[RegradeRecord]:
    """One record per grounded-summary attempt, in file order. Calls no model.

    Raises `ResultsError` for an attempt recorded by a grader version this code does not have.
    """
    cases: dict[str, tuple[SuiteCases, SummaryCase]] = {}
    for group in suites:
        if group.suite is Suite.GROUNDED_SUMMARY:
            cases = {c.id: (group, c) for c in group.cases if isinstance(c, SummaryCase)}
    latest: dict[tuple[str, str, str, int], AttemptRecord] = {}
    for record in records:
        if isinstance(record, AttemptRecord) and record.suite == Suite.GROUNDED_SUMMARY.value:
            if record.grader_version not in GRADER_VERSIONS:
                raise ResultsError(
                    f"{record.model} {record.case_id} run {record.run} was graded by grader "
                    f"version {record.grader_version}, which this code does not have"
                )
            latest[record.key] = record
    return [_regrade_one(a, cases.get(a.case_id)) for a in latest.values()]


def _regrade_one(
    attempt: AttemptRecord, found: tuple[SuiteCases, SummaryCase] | None
) -> RegradeRecord:
    old = Verdict(attempt.grader_version, attempt.outcome.value, attempt.reasons)

    def result(status: RegradeStatus, new: Verdict | None = None) -> RegradeRecord:
        return RegradeRecord(
            attempt.model,
            attempt.suite,
            attempt.case_id,
            attempt.case_hash,
            attempt.run,
            status.value,
            old,
            new,
        )

    if found is None or case_hash(*found) != attempt.case_hash:
        return result(RegradeStatus.CASE_CHANGED)
    if attempt.grader_version == GRADER_VERSION:
        return result(RegradeStatus.ALREADY_CURRENT)
    if attempt.outcome is Outcome.ERROR or attempt.output.get("tool_calls"):
        return result(RegradeStatus.NO_ANSWER)
    _, case = found
    reply = ChatResult(
        content=str(attempt.output.get("content", "")),
        tool_calls=(),
        thinking="",
        prompt_tokens=0,
        completion_tokens=0,
        duration_ms=0.0,
        model=attempt.model,
    )
    answer, _ = parse_answer(
        case, reply, accept_code_fence=bool(attempt.settings.get("accept_code_fence"))
    )
    if answer is None:
        return result(RegradeStatus.UNPARSEABLE)
    recorded = grade_summary(case, answer, grader_version=attempt.grader_version)
    if _codes(recorded.reasons) != [r["code"] for r in attempt.reasons]:
        return result(RegradeStatus.RECORDED_MISMATCH)
    current = grade_summary(case, answer, grader_version=GRADER_VERSION)
    return result(
        RegradeStatus.REGRADED,
        Verdict(
            GRADER_VERSION,
            (Outcome.PASS if current.passed else Outcome.FAIL).value,
            [r.as_dict() for r in current.reasons],
        ),
    )


def _codes(reasons: Iterable[Any]) -> list[str]:
    return [r.code for r in reasons]


def status_counts(regrades: Sequence[RegradeRecord]) -> Counter[str]:
    return Counter(r.status for r in regrades)


# --- the regrade file -----------------------------------------------------------------------


def to_json(record: RegradeRecord) -> str:
    line = json.dumps(asdict(record), ensure_ascii=False, separators=(",", ":"))
    return line.replace("\u2014", "\\u2014")


def from_json(line: str) -> RegradeRecord:
    data = json.loads(line)
    if not isinstance(data, dict) or data.get("type") != "regrade":
        raise ValueError("not a regrade record")
    if data.get("version") != REGRADE_FORMAT_VERSION:
        raise ValueError(f"unsupported regrade version {data.get('version')!r}")
    return RegradeRecord(
        model=data["model"],
        suite=data["suite"],
        case_id=data["case_id"],
        case_hash=data["case_hash"],
        run=data["run"],
        status=RegradeStatus(data["status"]).value,
        old=Verdict(**data["old"]),
        new=Verdict(**data["new"]) if data["new"] else None,
    )


def read_regrades(path: Path) -> list[RegradeRecord]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ResultsError(f"cannot read {path}: {exc}") from exc
    records: list[RegradeRecord] = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            records.append(from_json(line))
        except (ValueError, TypeError, KeyError) as exc:
            raise ResultsError(f"{path}:{number}: bad regrade record: {exc}") from exc
    return records


def write_regrades(path: Path, regrades: Iterable[RegradeRecord]) -> None:
    """Create the file. It refuses to replace one, so a regrade is never silently rewritten."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        handle = path.open("x", encoding="utf-8")
    except FileExistsError as exc:
        raise ResultsError(f"{path} already exists; pick a new file or delete it first") from exc
    with handle:
        for record in regrades:
            handle.write(to_json(record) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
