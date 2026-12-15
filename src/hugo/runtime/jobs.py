"""What the worker runs for each kind of event. In 6a that is triage, always a dry run.

The nightly event runs the same triage as `hugo triage`: the correction scan, then the newest
inbox and spam-folder mail. A `new_mail` event reads only the inbox UIDs its poll found. Any
number of triage events share one run, and an email in several of them is decided once.

A retried event never repeats work: mail that an earlier attempt at the same events already
decided, as the message ledger shows, is skipped. Mail the model could not answer is not
counted as decided, so the attempt fails and the event is retried, up to the cap.
"""

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from hugo.brain.mailstate import ACCOUNT
from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.config import AppConfig
from hugo.mail.imap import MailClient
from hugo.model.client import ModelClient
from hugo.runtime.store import Event, EventKind
from hugo.skills.loader import load_skill
from hugo.triage.pipeline import SKILL_NAME, NewMail, TriagePlan, triage_in_run

MAX_INSTRUCTIONS_BYTES = 64_000
EMAIL_NEEDS_OWNER = "email_needs_owner"


class JobFailedError(Exception):
    """The job finished but must be retried, such as when the model was unreachable."""


@dataclass
class JobResult:
    """What a job reports: pointers (item ref, Message-ID) to what needs the owner."""

    needs_owner: list[tuple[str, str]] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)


class Job(Protocol):
    skill: str

    def __call__(
        self, brain: Brain, run: Run, events: Sequence[Event], *, earlier: Sequence[str]
    ) -> JobResult: ...


def load_instructions(brain: Brain, run: Run, path: Path) -> str | None:
    """The owner's standing instructions, read fresh by every run. Only that they were read,
    their size and a hash are logged, never their text. In 6a nothing puts them in a prompt."""
    if not path.exists():
        brain.log(run, LogKind.OUTCOME, Actor.CODE, data={"instructions": "absent"})
        return None
    raw = path.read_bytes()
    if len(raw) > MAX_INSTRUCTIONS_BYTES:
        brain.log(
            run,
            LogKind.CHECK_FAILED,
            Actor.CODE,
            data={"instructions": "too_large", "bytes": len(raw)},
        )
        return None
    brain.log(
        run,
        LogKind.OUTCOME,
        Actor.CODE,
        data={
            "instructions": "loaded",
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest()[:16],
        },
    )
    return raw.decode("utf-8", "replace")


def decided_in(brain: Brain, runs: Sequence[str]) -> Callable[[str, int, int], bool]:
    """Whether the ledger shows an email decided, not failed, by one of `runs`."""
    decided = (
        {
            (row["folder"], row["uidvalidity"], row["uid"])
            for row in brain.conn.execute(
                f"SELECT folder, uidvalidity, uid FROM messages WHERE account = ? "
                f"AND status IN ('labelled', 'needs_owner') "
                f"AND run_id IN ({','.join('?' * len(runs))})",
                (ACCOUNT, *runs),
            )
        }
        if runs
        else set()
    )

    def done(folder: str, uidvalidity: int, uid: int) -> bool:
        return (folder, uidvalidity, uid) in decided

    return done


class TriageJob:
    skill = SKILL_NAME

    def __init__(
        self,
        config: AppConfig,
        *,
        open_mail: Callable[[], MailClient],
        open_model: Callable[[Brain], ModelClient],
    ) -> None:
        self._config = config
        self._open_mail = open_mail
        self._open_model = open_model

    def __call__(
        self, brain: Brain, run: Run, events: Sequence[Event], *, earlier: Sequence[str]
    ) -> JobResult:
        if not run.dry_run:
            raise JobFailedError("the runtime triages only in a dry run")
        config = self._config
        load_instructions(brain, run, config.paths.instructions)
        nightly = any(e.kind is EventKind.TRIAGE_NIGHTLY for e in events)
        plan = TriagePlan(
            inbox_limit=config.triage.inbox_limit,
            spam_limit=config.triage.spam_limit,
            newest=nightly,
            new_mail=tuple(_new_mail(e.payload) for e in events if e.kind is EventKind.NEW_MAIL),
            scan_corrections=nightly,
            already_done=decided_in(brain, earlier),
        )
        skill = load_skill(config.paths.skills_dir, SKILL_NAME, owner=brain.owner().display_name)
        model = self._open_model(brain)
        mail = self._open_mail()
        try:
            report = triage_in_run(
                brain, run, model, mail, skill, plan=plan, history_days=config.triage.history_days
            )
        finally:
            mail.close()
        errors = sum(1 for e in report.emails if e.status == "model_error")
        if errors:
            raise JobFailedError(f"{errors} email(s) had no answer from the model")
        rows = brain.conn.execute(
            f"SELECT folder, uidvalidity, uid, message_id FROM messages WHERE account = ? "
            f"AND status = 'needs_owner' AND run_id IN ({','.join('?' * (len(earlier) + 1))}) "
            f"ORDER BY id",
            (ACCOUNT, *earlier, run.id),
        ).fetchall()
        return JobResult(
            needs_owner=[
                (f"yahoo:{r['folder']}:{r['uidvalidity']}:{r['uid']}", r["message_id"])
                for r in rows
            ],
            counts={"emails": len(report.emails), "skipped": report.skipped},
        )


def _new_mail(payload: Mapping[str, object]) -> NewMail:
    return NewMail(
        uidvalidity=int(str(payload["uidvalidity"])),
        after_uid=int(str(payload["after_uid"])),
        uidnext=int(str(payload["uidnext"])),
    )
