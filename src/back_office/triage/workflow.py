"""Morning triage as a plain state machine. Code picks every transition; no model does.

```
FETCH     list the account's unread mail and read each message        (read-only Gmail calls)
CLASSIFY  decide() sorts each message into one category               (the only judgment call
                                                                       that may reach a backend)
SUMMARIZE the messages that need attention get a summary with quotes  (the LocalSummarizer)
PROPOSE   one proposal record per such message, in "Needs you"
any state --a sign-in problem or a failed write--> FAILED
PROPOSE --done--> DONE
```

Nothing here sends, deletes, labels, moves, or drafts mail. The workflow is given a
`GmailClient`, whose public methods only read, and it calls only `unread` and `message`. Reading
does not mark mail as read, so an unread message stays unread until the captain handles it.
A proposal is a record only: see `proposal.py`.

Mail text goes to `decide()` as `Content` built by `back_office.gmail.content`, which is what
binds the mail's source, so the per-source switch judges exactly the mail it would send. The
account is the one the client proved when `connect` opened it: the workflow is never told an
account label, so it cannot label one mailbox's mail as another's. `decide()` gives the mail to
its `LocalDecider`s on this machine, and to the cloud backend only through its switch. Apart from
`decide()`, mail text goes only to the `LocalSummarizer`, the one summarizer a `TriageSetup`
accepts. Mail text
is never logged here. The report and the log hold ids, categories, and class names only.
A message that cannot be read or summarized is never hidden: a summary written by code stands
in for a missing model summary, and a message that cannot be read is reported with the name of
the error.
"""

from dataclasses import dataclass, field
from enum import StrEnum, auto

from back_office.decide.core import CloudSlotError, Decided, DecisionSetup, LogScope, decide
from back_office.decide.local import DeciderNotLocalError
from back_office.decide.source import Content
from back_office.evals.cases import LABELS
from back_office.gmail.client import MAX_UNREAD, GmailClient
from back_office.gmail.content import message_content, message_headers
from back_office.gmail.errors import GmailAuthError, SignInRequiredError
from back_office.summarizer import LocalSummarizer
from back_office.tasks import TaskStore, make_title, new_request_id, new_task_id, truncate_words
from back_office.triage.proposal import (
    AGENT,
    ATTENTION,
    UNDECIDED,
    Proposal,
    ProposedAction,
    write_proposal,
)
from back_office.triage.summary import check_summary

OTHER = "other"
CATEGORIES: tuple[str, ...] = (*LABELS, OTHER)
"""The eval's category labels, read from `evals/cases.py`, plus "other"."""

DEFAULT_MAX_MESSAGES = 25
SUMMARIZER_NOT_LOCAL = "summarizer_not_local"  # a forced setup's summarizer was refused
DECIDER_NOT_LOCAL = "decider_not_local"  # a forced decision setup's backend was refused
CLOUD_SLOT_NOT_A_GATE = "cloud_slot_not_a_gate"  # a forced decision setup's cloud slot was refused
FALLBACK_WORDS = 40

QUESTION = (
    "Which category best describes this email? Answer with exactly one option.\n"
    + "\n".join(f"- {name}: {description}" for name, description in LABELS.items())
    + f"\n- {OTHER}: None of the above fits."
)


class State(StrEnum):
    FETCH = auto()
    CLASSIFY = auto()
    SUMMARIZE = auto()
    PROPOSE = auto()
    DONE = auto()
    FAILED = auto()


@dataclass(frozen=True)
class TriageSetup:
    """What a run uses. Fixed before it starts.

    `summarizer` reads full mail text, so it must be exactly a `LocalSummarizer`, which reaches
    a model only through a `LocalModel` on this machine. Any other object is refused here,
    before any mail is read: a cloud backend, an object that only looks like a summarizer, or
    a subclass. `decisions` must be exactly a `DecisionSetup`, which holds only `LocalDecider`s
    in its local slots, so mail reaches the cloud backend only through `decide()` and its switch.
    """

    decisions: DecisionSetup
    summarizer: LocalSummarizer
    store: TaskStore
    max_messages: int = DEFAULT_MAX_MESSAGES

    def __post_init__(self) -> None:
        if type(self.decisions) is not DecisionSetup:
            raise TypeError("decisions must be a DecisionSetup, whose local backends are local")
        if type(self.summarizer) is not LocalSummarizer:
            raise TypeError("the summarizer must be a LocalSummarizer, which runs on this machine")
        if type(self.max_messages) is not int or not 1 <= self.max_messages <= MAX_UNREAD:
            raise ValueError(f"max_messages must be a whole number from 1 to {MAX_UNREAD}")


@dataclass(frozen=True)
class MessageOutcome:
    """What happened to one message. `problem` is a class name or a fixed code, never text
    from the mail or from an exception."""

    message_id: str
    category: str | None = None  # None: not read, or no backend gave a confident answer
    action: ProposedAction | None = None
    task_id: str | None = None  # the proposal record, when one was written
    summary_from_model: bool = False
    problem: str | None = None


@dataclass(frozen=True)
class TriageReport:
    state: State  # DONE or FAILED
    request_id: str
    account: str
    outcomes: tuple[MessageOutcome, ...]
    more_unread: bool = False  # unread mail beyond `max_messages` was not looked at
    error: str | None = None  # the class name or fixed code that ended a FAILED run

    @property
    def proposals(self) -> tuple[MessageOutcome, ...]:
        return tuple(o for o in self.outcomes if o.task_id is not None)


@dataclass
class _Item:
    """One message on its way through the states."""

    message_id: str
    subject: str
    sender: str
    content: Content
    decided: Decided | None = None
    action: ProposedAction | None = None
    summary: str = ""
    quotes: tuple[str, ...] = ()
    summary_from_model: bool = False
    task_id: str | None = None
    problem: str | None = None


@dataclass
class _Run:
    setup: TriageSetup
    gmail: GmailClient
    request_id: str = field(default_factory=new_request_id)
    log_task_id: str = field(default_factory=new_task_id)  # groups this run's DECISION records
    items: list[_Item] = field(default_factory=list)
    skipped: list[MessageOutcome] = field(default_factory=list)
    more_unread: bool = False
    error: str | None = None


def run_triage(gmail: GmailClient, setup: TriageSetup) -> TriageReport:
    """Triage the unread mail of the mailbox `gmail` opened. Whose mail it is comes from
    `gmail.address`, which `connect` proved, so there is no separate label to get wrong."""
    if type(gmail) is not GmailClient:
        raise TypeError("run_triage needs the GmailClient that connect() opened")
    if type(setup) is not TriageSetup:
        raise TypeError("run_triage needs a TriageSetup")
    run = _Run(setup, gmail)
    state = State.FETCH
    while state not in {State.DONE, State.FAILED}:
        match state:
            case State.FETCH:
                state = _fetch(run)
            case State.CLASSIFY:
                state = _classify(run)
            case State.SUMMARIZE:
                state = _summarize(run)
            case State.PROPOSE:
                state = _propose(run)
    return _report(run, state)


def _fetch(run: _Run) -> State:
    try:
        page = run.gmail.unread(run.setup.max_messages)
    except GmailAuthError as exc:
        run.error = type(exc).__name__
        return State.FAILED
    run.more_unread = page.more
    for ref in page.messages:
        try:
            fetched = run.gmail.message(ref.id)
            content = message_content(fetched)
            headers = message_headers(fetched)
        except SignInRequiredError as exc:
            run.error = type(exc).__name__  # every later read would fail the same way
            return State.FAILED
        except GmailAuthError as exc:
            run.skipped.append(MessageOutcome(ref.id, problem=type(exc).__name__))
            continue
        run.items.append(
            _Item(ref.id, headers.get("Subject", ""), headers.get("From", ""), content)
        )
    return State.CLASSIFY


def _classify(run: _Run) -> State:
    for step, item in enumerate(run.items, start=1):
        scope = LogScope(run.request_id, run.log_task_id, AGENT, step)
        try:
            result = decide(
                QUESTION, CATEGORIES, item.content, setup=run.setup.decisions, scope=scope
            )
        except OSError as exc:  # decide() could not write its DECISION record
            run.error = type(exc).__name__
            item.problem = run.error
            return State.FAILED
        except DeciderNotLocalError:
            # `DecisionSetup` checked its backends, but a frozen dataclass can still be forced.
            # decide() refused the slot before giving it any text, and every later call would too.
            run.error = DECIDER_NOT_LOCAL
            item.problem = run.error
            return State.FAILED
        except CloudSlotError:
            run.error = CLOUD_SLOT_NOT_A_GATE
            item.problem = run.error
            return State.FAILED
        if isinstance(result, Decided):
            item.decided = result
            item.action = ATTENTION.get(result.option)
        else:
            item.action = UNDECIDED
    return State.SUMMARIZE


def _summarize(run: _Run) -> State:
    if type(run.setup.summarizer) is not LocalSummarizer:
        # `TriageSetup` checked this, but a frozen dataclass can still be forced. Mail text goes
        # to no summarizer but the local one, so the run stops before any is given to it.
        run.error = SUMMARIZER_NOT_LOCAL
        return State.FAILED
    for item in run.items:
        if item.action is None:
            continue
        text = item.content.text
        try:
            checked = check_summary(run.setup.summarizer.summarize(text), text)
        except Exception as exc:
            checked = None
            item.problem = type(exc).__name__
        if checked is not None:
            item.summary, item.quotes, item.summary_from_model = checked.text, checked.quotes, True
            continue
        item.problem = item.problem or "unverified_summary"
        item.summary, item.quotes = _fallback(item)
    return State.PROPOSE


def _fallback(item: _Item) -> tuple[str, tuple[str, ...]]:
    """A summary written by code: who it is from and its subject, quoted from the headers."""
    who = item.sender or "an unknown sender"
    summary = truncate_words(f"From {who}: {item.subject or '(no subject)'}", FALLBACK_WORDS)
    quotes = (f"Subject: {item.subject}",) if item.subject else ()
    return summary, quotes


def _propose(run: _Run) -> State:
    for item in run.items:
        if item.action is None:
            continue
        decided = item.decided
        proposal = Proposal(
            request_id=run.request_id,
            account=run.gmail.account,
            message_id=item.message_id,
            subject=make_title(item.subject),
            category=decided.option if decided else None,
            confidence=decided.confidence if decided else None,
            decided_by=decided.backend.value if decided else None,
            model=decided.attempts[-1].model if decided else "none",
            action=item.action,
            summary=item.summary,
            quotes=item.quotes,
        )
        try:
            item.task_id = write_proposal(run.setup.store, run.setup.decisions.logger, proposal).id
        except OSError as exc:
            run.error = type(exc).__name__
            return State.FAILED
    return State.DONE


def _report(run: _Run, state: State) -> TriageReport:
    outcomes = [
        MessageOutcome(
            message_id=item.message_id,
            category=item.decided.option if item.decided else None,
            action=item.action,
            task_id=item.task_id,
            summary_from_model=item.summary_from_model,
            problem=item.problem,
        )
        for item in run.items
    ]
    return TriageReport(
        state=state,
        request_id=run.request_id,
        account=run.gmail.account,
        outcomes=(*run.skipped, *outcomes),
        more_unread=run.more_unread,
        error=run.error,
    )
