"""What every runtime job shares: what it returns, and how it says it must be retried."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from hugo.brain.store import Brain, Run
from hugo.runtime.store import Event

EMAIL_NEEDS_OWNER = "email_needs_owner"
ACTION_WAITING = "action_waiting"


class JobFailedError(Exception):
    """The job finished but must be retried, such as when the model was unreachable."""


@dataclass
class JobResult:
    """What a job reports: pointers (item ref, Message-ID) to emails that need the owner, and
    pointers ("action:<id>") to moves waiting for the owner's approval."""

    needs_owner: list[tuple[str, str]] = field(default_factory=list)
    actions_waiting: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)


class Job(Protocol):
    skill: str

    @property
    def dry_run(self) -> bool: ...

    def __call__(
        self, brain: Brain, run: Run, events: Sequence[Event], *, earlier: Sequence[str]
    ) -> JobResult: ...
