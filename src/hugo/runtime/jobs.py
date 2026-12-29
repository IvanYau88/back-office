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
from datetime import datetime
from pathlib import Path

from hugo.brain.mailstate import ACCOUNT
from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.config import AppConfig
from hugo.jobsearch.run import track_ledger
from hugo.mail.imap import MailClient
from hugo.model.client import ModelClient
from hugo.runtime.actions import propose_moves
from hugo.runtime.base import (
    ACTION_WAITING,
    EMAIL_NEEDS_OWNER,
    Job,
    JobFailedError,
    JobResult,
)
from hugo.runtime.clock import system_clock
from hugo.runtime.store import Event, EventKind
from hugo.skills.loader import load_skill
from hugo.triage.pipeline import SKILL_NAME, NewMail, TriagePlan, triage_in_run

MAX_INSTRUCTIONS_BYTES = 64_000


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
    dry_run = True  # the runtime triages only in a dry run; moves wait for the owner

    def __init__(
        self,
        config: AppConfig,
        *,
        open_mail: Callable[[], MailClient],
        open_model: Callable[[Brain], ModelClient],
        clock: Callable[[], datetime] = system_clock,
    ) -> None:
        self._config = config
        self._open_mail = open_mail
        self._open_model = open_model
        self._clock = clock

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
        tracked = None
        if config.jobs.after_triage:
            # A fresh login: the server may have dropped the triage's own while it sat idle
            # through the model's answers, and a long batch then failed after all its work.
            mail = self._open_mail()
            try:
                tracked = track_ledger(brain, run, model, mail, config, now=self._clock())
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
        proposed = propose_moves(brain, run, [*earlier, run.id], now=self._clock())
        waiting = (
            [f"action:{a}" for a in proposed] if config.triage.allow_moves else []
        )  # with live moves off an approval could do nothing, so no nudge
        return JobResult(
            actions_waiting=waiting,
            needs_owner=[
                (f"yahoo:{r['folder']}:{r['uidvalidity']}:{r['uid']}", r["message_id"])
                for r in rows
            ]
            + [(f"jobs:{e.ref}", e.message_id) for e in (tracked.needs_owner if tracked else [])],
            counts={
                "emails": len(report.emails),
                "skipped": report.skipped,
                "actions_proposed": len(proposed),
                "job_emails": len(tracked.emails) if tracked else 0,
            },
        )


def _new_mail(payload: Mapping[str, object]) -> NewMail:
    return NewMail(
        uidvalidity=int(str(payload["uidvalidity"])),
        after_uid=int(str(payload["after_uid"])),
        uidnext=int(str(payload["uidnext"])),
    )


__all__ = ["ACTION_WAITING", "EMAIL_NEEDS_OWNER", "Job", "JobFailedError", "JobResult"]
