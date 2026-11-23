"""A proposal is a record on the board, never an action.

Writing one makes a task folder in `needs_you` status, so it shows in "Needs you" until the
captain allows or denies it. Allow and Deny only record the captain's choice (see
`admin/decisions.py`). Nothing in this package sends, deletes, labels, moves, or drafts mail,
and `ProposedAction` is a description, not something code can run.
"""

from dataclasses import dataclass
from enum import StrEnum

from back_office.logs import LogRecord, StepLogger, StepStatus, StepType, now_iso
from back_office.tasks import (
    TaskRecord,
    TaskStatus,
    TaskStore,
    render_result,
)

AGENT = "triage"
TERMINAL_STATE = "proposed"
NOTHING_DONE = "Nothing has been sent, deleted, labeled, or drafted."


class ProposedAction(StrEnum):
    REPLY = "reply"
    REVIEW = "review"
    REPORT_SUSPICIOUS = "report_suspicious"


ACTION_TEXT: dict[ProposedAction, str] = {
    ProposedAction.REPLY: "Reply to this message or do what it asks.",
    ProposedAction.REVIEW: "Read this message yourself: it could not be sorted with confidence.",
    ProposedAction.REPORT_SUSPICIOUS: (
        "Treat this message as suspicious: do not open its links or attachments, "
        "and consider reporting it."
    ),
}

# The categories that need the captain, and what to propose. Every other category gets nothing.
# "other" and a message `decide()` could not sort both come to the captain: hiding a message
# nothing could place is worse than one extra card.
ATTENTION: dict[str, ProposedAction] = {
    "needs-action": ProposedAction.REPLY,
    "suspicious": ProposedAction.REPORT_SUSPICIOUS,
    "other": ProposedAction.REVIEW,
}
UNDECIDED = ProposedAction.REVIEW


@dataclass(frozen=True)
class Proposal:
    """Everything one board card says. `summary` and `quotes` come from the message."""

    request_id: str
    account: str
    message_id: str
    subject: str
    category: str | None  # None when `decide()` reached no accepted answer
    confidence: float | None
    decided_by: str | None
    model: str
    action: ProposedAction
    summary: str
    quotes: tuple[str, ...]

    @property
    def source(self) -> str:
        """The evidence source name: the same one the read tool uses for this message."""
        return f"gmail:{self.account}:{self.message_id}"


def write_proposal(store: TaskStore, logger: StepLogger, proposal: Proposal) -> TaskRecord:
    """Write one `needs_you` task. Its result.md holds the summary, the proposed action in
    words, and the evidence quotes.

    The task also gets one TERMINAL step record carrying its request id, because the admin page
    records Allow and Deny against the request id it finds in the task's step log. The record
    holds the category and the action, never any mail text.
    """
    record = store.create(
        proposal.model,
        agent=AGENT,
        title=proposal.subject or "(no subject)",
        request_id=proposal.request_id,
    )
    store.finish(
        record,
        status=TaskStatus.NEEDS_YOU,
        result_md=render_result(
            proposal.summary,
            _details(proposal),
            [(proposal.source, quote) for quote in proposal.quotes],
        ),
        terminal_state=TERMINAL_STATE,
        failure_reason=None,
        steps=0,
        tokens_used=0,
    )
    logger.write(
        LogRecord(
            request_id=proposal.request_id,
            task_id=record.id,
            timestamp=now_iso(),
            agent=AGENT,
            model=proposal.model,
            step=1,
            step_type=StepType.TERMINAL,
            input=None,
            output={
                "state": TERMINAL_STATE,
                "action": proposal.action.value,
                "category": proposal.category,
            },
            duration_ms=0.0,
            status=StepStatus.OK,
        )
    )
    return record


def _details(proposal: Proposal) -> str:
    if proposal.category is None:
        sorted_as = "Category: none. No backend gave a confident answer."
    else:
        sorted_as = (
            f"Category: {proposal.category} "
            f"(confidence {proposal.confidence:.2f}, decided by {proposal.decided_by})."
        )
    lines = [
        sorted_as,
        f"Proposed action: {ACTION_TEXT[proposal.action]}",
        f"Message: {proposal.source}",
        NOTHING_DONE,
    ]
    return "\n".join(lines)
