"""The nightly notes job, after the mail sort: propose lines for the owner's notes from what is
already in `state.db`. It opens no mailbox and no network connection.

- Each open job application proposes one line in code's words: its stage and next step.
- Each important or personal email of the last `DAYS` days that was not looked at yet goes to
  the model with its stored first lines cut into numbered sentences. The model only chooses:
  the number of one sentence worth keeping, or 0, and whether it is about a person, a project,
  or a plan. Code copies that sentence and names the note, after the sender or the subject.

Nothing here is kept: every line waits for the owner (`store.propose`).
"""

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from hugo.brain.mailstate import ACCOUNT
from hugo.brain.store import Brain, Run
from hugo.config import AppConfig
from hugo.jobsearch.store import applications
from hugo.model.client import DecisionStatus, ModelClient
from hugo.notes.markdown import write_notes
from hugo.notes.store import MAX_TEXT, MAX_TITLE, NOTE_SKILL, clean, mark_seen, notes, propose, seen
from hugo.runtime.base import JobFailedError, JobResult
from hugo.runtime.clock import iso, system_clock
from hugo.runtime.store import Event
from hugo.skills.loader import Skill, load_skill

DAYS = 30
MAX_EMAILS = 25  # read by the model in one night
MAX_SENTENCES = 8
MIN_SENTENCE = 15
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_REPLY = re.compile(r"^(?:(?:re|fw|fwd)\s*:\s*)+", re.IGNORECASE)
# A login code or a link is never a note, whatever the model says.
_NEVER = re.compile(
    r"https?:|www\.|\b(?:password|passcode|otp|verification|one-time|security code|pin)\b"
    r"|\bcode\b.*\d{4}|\d{4}.*\bcode\b|unsubscribe",
    re.IGNORECASE,
)


class NotesJob:
    skill = NOTE_SKILL
    dry_run = False  # it writes proposals only; it never touches mail

    def __init__(
        self,
        config: AppConfig,
        *,
        open_model: Callable[[Brain], ModelClient],
        clock: Callable[[], datetime] = system_clock,
    ) -> None:
        self._config = config
        self._open_model = open_model
        self._clock = clock

    def __call__(
        self, brain: Brain, run: Run, events: Sequence[Event], *, earlier: Sequence[str]
    ) -> JobResult:
        now = self._clock()
        jobs = _from_applications(brain, run, now=now)
        read, found = self._from_mail(brain, run, now=now)
        write_notes(notes(brain), self._config.paths.data_dir / "notes")
        return JobResult(counts={"applications": jobs, "emails": read, "proposed": jobs + found})

    def _from_mail(self, brain: Brain, run: Run, *, now: datetime) -> tuple[int, int]:
        rows = brain.conn.execute(
            "SELECT m.*, (SELECT c.label FROM corrections c WHERE c.source = 'owner' "
            "AND c.folder = m.folder AND c.uidvalidity = m.uidvalidity AND c.uid = m.uid "
            "ORDER BY c.id DESC LIMIT 1) AS owner_label FROM messages m "
            "WHERE m.account = ? AND m.sent_at >= ? AND m.excerpt <> '' "
            "AND m.message_id <> '' ORDER BY m.sent_at DESC, m.id DESC",
            (ACCOUNT, iso(now - timedelta(days=DAYS))),
        ).fetchall()
        wanted = [
            r
            for r in rows
            if (r["owner_label"] or (r["label"] if r["status"] == "labelled" else None))
            in {"important", "personal"}
        ]
        model: ModelClient | None = None
        skill: Skill | None = None
        read = found = 0
        for row in wanted:
            ref = f"mail:{row['message_id']}"[:200]
            if read == MAX_EMAILS or seen(brain, ref):
                continue
            choices = sentences(row["excerpt"])
            if choices:
                if model is None or skill is None:
                    model = self._open_model(brain)
                    skill = load_skill(
                        self._config.paths.skills_dir, NOTE_SKILL, owner=brain.owner().display_name
                    )
                read += 1
                name = row["sender_name"] or row["sender"]
                decision = model.decide(
                    run,
                    skill,
                    {
                        "from": name,
                        "subject": row["subject"] or "",
                        "sentences": {str(n): s for n, s in enumerate(choices, 1)},
                    },
                    checks=[partial(_choice_problems, len(choices))],
                    item_ref=ref,
                )
                if decision.status is DecisionStatus.MODEL_ERROR:
                    raise JobFailedError("the model could not be reached")
                picked = decision.output if decision.status is DecisionStatus.OK else None
                if picked and picked["keep"]:
                    kind = str(picked["about"])
                    title = name if kind == "person" else _REPLY.sub("", row["subject"] or name)
                    with brain.transaction():
                        propose(
                            brain,
                            run,
                            title=_short(title or name),
                            kind=kind,
                            text=choices[int(picked["keep"]) - 1],
                            detail="",
                            source="email",
                            ref=ref,
                            said_at=row["sent_at"],
                            now=now,
                        )
                    found += 1
                    continue
            with brain.transaction():
                mark_seen(brain, run, ref)
        return read, found


def sentences(excerpt: str) -> list[str]:
    """The stored start of an email as whole sentences code may copy. The last one is left out
    when the ledger cut it."""
    found = [s.strip() for s in _SENTENCE.split(" ".join(excerpt.split()))]
    return [
        clean(s, MAX_TEXT, "sentence")
        for s in found
        if MIN_SENTENCE <= len(s) <= MAX_TEXT
        and not s.endswith("\N{HORIZONTAL ELLIPSIS}")
        and _NEVER.search(s) is None
    ][:MAX_SENTENCES]


def _choice_problems(top: int, output: Mapping[str, Any]) -> list[str]:
    if int(output["keep"]) > top:
        return [f"keep must be 0 to {top}: there are {top} sentences"]
    return []


def _short(title: str) -> str:
    line = " ".join(title.split())
    return (
        line
        if len(line) <= MAX_TITLE
        else line[: MAX_TITLE - 1].rstrip() + "\N{HORIZONTAL ELLIPSIS}"
    )


def _from_applications(brain: Brain, run: Run, *, now: datetime) -> int:
    n = 0
    for job in applications(brain):
        ref = f"application:{job.id}:{job.stage}:{job.next_step_due or ''}"
        if not job.open or seen(brain, ref):
            continue
        due = f", next step due {job.next_step_due}" if job.next_step_due else ""
        with brain.transaction():
            propose(
                brain,
                run,
                title=_short(job.company),
                kind="plan",
                text=_short(job.role) if job.role else "",
                detail=f"Job application, {job.stage}{due}",
                source="application",
                ref=ref,
                said_at=job.last_activity,
                now=now,
            )
        n += 1
    return n
