"""The applications table and the emails behind each application, in `state.db`.

Every change happens inside a run and writes a `raw_log` entry: `memory_change` for what code
or the model did, `correction` for what the owner did. Only short fields are stored (a company,
a role, a stage, dates, Message-IDs, a sender address), never any part of an email's body.

The owner wins. A field the owner set is recorded in `owner_set` with when, and neither code nor
the model changes it afterwards, with one exception: the stage, which a newer email may move on,
because the email is news the owner's edit could not have known. An email the owner linked is
never moved by tracking, and an email the owner unlinked is never linked again.

CareerOps, the owner's Claude chat, may add an application or move one on (`report_job`), never
one whose stage the owner set. `lead` is its stage before `applied`: a job found and not applied
for. No email leads there, so it is not one of `STAGES`, which is what the model may choose.
"""

import json
import re
import sqlite3
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from hugo.brain.db import BrainError
from hugo.brain.store import Actor, Brain, LogKind, Run, now_iso
from hugo.runtime.clock import iso

STAGES = ("applied", "screening", "interviewing", "offer", "rejected", "withdrawn", "closed")
LEAD = "lead"
BOARD_STAGES = (LEAD, *STAGES)  # what the owner and CareerOps may set
OPEN_STAGES = frozenset({"applied", "screening", "interviewing", "offer"})
OWNER_FIELDS = ("company", "role", "stage", "next_step_due", "notes")
MAX_COMPANY = 100
MAX_ROLE = 120
MAX_NOTES = 500
MAX_LOGGED = 120  # how much of a company or role a log entry keeps


_DECIDED_BY = {Actor.OWNER: "owner", Actor.HUGO: "model", Actor.CODE: "code"}


class JobsError(BrainError):
    """A job-tracking change was refused: unknown id, bad value, or no change."""


@dataclass(frozen=True)
class Application:
    id: int
    company: str
    role: str
    stage: str
    source: str  # mail, owner, or careerops
    first_seen: str
    last_activity: str
    next_step_due: str | None
    notes: str
    owner_set: dict[str, str]  # field -> when the owner set it
    merged_into: int | None
    updated_at: str

    @property
    def open(self) -> bool:
        return self.merged_into is None and self.stage in OPEN_STAGES


@dataclass(frozen=True)
class LinkedEmail:
    application_id: int
    message_id: str
    sender: str
    sent_at: str
    linked_by: str
    stage_before: str | None
    stage_after: str | None
    stage_by: str | None
    linked_at: str


def check_text(value: str, limit: int, what: str, *, empty_ok: bool = False) -> str:
    """`value` as one tidy line, or `JobsError`."""
    text = " ".join(value.split())
    if not text and not empty_ok:
        raise JobsError(f"{what} cannot be empty")
    if len(text) > limit:
        raise JobsError(f"{what} must be at most {limit} characters")
    if any(unicodedata.category(char).startswith("C") for char in text):
        raise JobsError(f"{what} cannot hold control or invisible characters")
    return text


def check_stage(stage: str) -> str:
    if stage not in BOARD_STAGES:
        raise JobsError(f"{stage!r} is not a stage: use one of {', '.join(BOARD_STAGES)}")
    return stage


def check_due(text: str) -> str:
    try:
        return date.fromisoformat(text.strip()).isoformat()
    except ValueError:
        raise JobsError(f"{text!r} is not a date: write it as YYYY-MM-DD") from None


# --- reading -------------------------------------------------------------------------------


def applications(brain: Brain, *, include_merged: bool = False) -> list[Application]:
    query = "SELECT * FROM applications"
    if not include_merged:
        query += " WHERE merged_into IS NULL"
    rows = brain.conn.execute(query + " ORDER BY last_activity DESC, id DESC").fetchall()
    return [_application(row) for row in rows]


def application(brain: Brain, app_id: int) -> Application:
    row = brain.conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
    if row is None:
        raise JobsError(f"there is no application {app_id}")
    return _application(row)


def live_application(brain: Brain, app_id: int) -> Application:
    """`app_id`, or the application it was merged into."""
    found = application(brain, app_id)
    seen = {found.id}
    while found.merged_into is not None:
        found = application(brain, found.merged_into)
        if found.id in seen:
            raise JobsError(f"application {app_id} is merged in a loop")
        seen.add(found.id)
    return found


def emails_of(brain: Brain, app_id: int) -> list[LinkedEmail]:
    rows = brain.conn.execute(
        "SELECT * FROM application_emails WHERE application_id = ? ORDER BY sent_at, id",
        (app_id,),
    ).fetchall()
    return [_linked(row) for row in rows]


def link_of(brain: Brain, message_id: str) -> LinkedEmail | None:
    row = brain.conn.execute(
        "SELECT * FROM application_emails WHERE message_id = ?", (message_id,)
    ).fetchone()
    return None if row is None else _linked(row)


def mail_status(brain: Brain, message_id: str) -> str | None:
    row = brain.conn.execute(
        "SELECT status FROM job_mail WHERE message_id = ?", (message_id,)
    ).fetchone()
    return None if row is None else str(row["status"])


def by_thread(brain: Brain, message_ids: Sequence[str]) -> int | None:
    """The live application an email in the same thread belongs to, if any."""
    wanted = [m for m in message_ids if m]
    if not wanted:
        return None
    marks = ",".join("?" * len(wanted))
    row = brain.conn.execute(
        f"SELECT application_id FROM application_emails WHERE message_id IN ({marks}) "
        f"ORDER BY sent_at DESC, id DESC LIMIT 1",
        wanted,
    ).fetchone()
    return None if row is None else live_application(brain, row["application_id"]).id


# Links code may build on. A model's match may be wrong, and a sender or domain link built on it
# would carry the mistake to every later email from there, so only these links count.
_TRUSTED = "('new', 'thread', 'sender', 'domain', 'owner')"


def by_sender(brain: Brain, address: str) -> int | None:
    """The live application mail from `address` already belongs to, if exactly one."""
    if not address:
        return None
    rows = brain.conn.execute(
        "SELECT DISTINCT application_id FROM application_emails WHERE sender = ? "
        f"AND linked_by IN {_TRUSTED}",
        (address,),
    ).fetchall()
    return _one_live(brain, [row["application_id"] for row in rows])


def by_domain(brain: Brain, domain: str) -> int | None:
    """The live application mail from `domain` already belongs to, if exactly one."""
    if not domain:
        return None
    rows = brain.conn.execute(
        "SELECT DISTINCT application_id FROM application_emails WHERE sender LIKE ? ESCAPE '\\' "
        f"AND linked_by IN {_TRUSTED}",
        ("%@" + domain.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_"),),
    ).fetchall()
    return _one_live(brain, [row["application_id"] for row in rows])


def _one_live(brain: Brain, ids: Sequence[int]) -> int | None:
    live = {live_application(brain, app_id).id for app_id in ids}
    return live.pop() if len(live) == 1 else None


# --- changes by code and the model ---------------------------------------------------------


def create(
    brain: Brain,
    run: Run,
    *,
    company: str,
    role: str,
    stage: str,
    source: str,
    first_seen: str,
    actor: Actor,
    notes: str = "",
    question: int | None = None,
) -> int:
    company = check_text(company, MAX_COMPANY, "a company")
    role = check_text(role, MAX_ROLE, "a role", empty_ok=True)
    notes = check_text(notes, MAX_NOTES, "notes", empty_ok=True)
    check_stage(stage)
    first_seen = utc(first_seen) or now_iso()
    owner_set = {f: now_iso() for f in ("company", "role", "stage")} if source == "owner" else {}
    with brain.transaction():
        cursor = brain.conn.execute(
            "INSERT INTO applications (company, role, stage, source, first_seen, last_activity, "
            "notes, owner_set, run_id, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                company,
                role,
                stage,
                source,
                first_seen,
                first_seen,
                notes,
                json.dumps(owner_set, sort_keys=True),
                run.id,
                now_iso(),
            ),
        )
        app_id = int(cursor.lastrowid or 0)
        brain.log(
            run,
            LogKind.CORRECTION if actor is Actor.OWNER else LogKind.MEMORY_CHANGE,
            actor,
            item_ref=f"application:{app_id}",
            data={
                "change": "application_added",
                "company": company[:MAX_LOGGED],
                "role": role[:MAX_LOGGED],
                "stage": stage,
                "source": source,
                **({"by": "careerops", "question": question} if question else {}),
            },
        )
    return app_id


def link(
    brain: Brain,
    run: Run,
    app_id: int,
    *,
    message_id: str,
    sender: str,
    sent_at: str,
    linked_by: str,
    actor: Actor,
) -> None:
    """Link one email to an application, which then was last active no earlier than it."""
    app = live_application(brain, app_id)
    sent_at = utc(sent_at)
    with brain.transaction():
        brain.conn.execute(
            "INSERT INTO application_emails (application_id, message_id, sender, sent_at, "
            "linked_by, run_id, linked_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (app.id, message_id, sender[:254], sent_at, linked_by, run.id, now_iso()),
        )
        if sent_at and sent_at > app.last_activity:
            brain.conn.execute(
                "UPDATE applications SET last_activity = ?, updated_at = ? WHERE id = ?",
                (sent_at, now_iso(), app.id),
            )
        if sent_at and sent_at < app.first_seen:
            brain.conn.execute(
                "UPDATE applications SET first_seen = ? WHERE id = ?", (sent_at, app.id)
            )
        set_mail_status(
            brain,
            run,
            message_id,
            "linked",
            decided_by=_DECIDED_BY[actor],
            log=False,
        )
        brain.log(
            run,
            LogKind.CORRECTION if actor is Actor.OWNER else LogKind.MEMORY_CHANGE,
            actor,
            item_ref=f"application:{app.id}",
            data={
                "change": "email_linked",
                "message_id": message_id[:200],
                "linked_by": linked_by,
                "sent_at": sent_at,
            },
        )


def move_stage(
    brain: Brain, run: Run, app_id: int, *, stage: str, message_id: str, sent_at: str
) -> bool:
    """The model's stage change from one linked email. It is refused, and logged as refused,
    when the owner set the stage after this email was sent."""
    check_stage(stage)
    app = live_application(brain, app_id)
    if stage == app.stage:
        return False
    owner_at = app.owner_set.get("stage")
    with brain.transaction():
        if owner_at is not None and not (sent_at and _after(sent_at, owner_at)):
            brain.log(
                run,
                LogKind.OUTCOME,
                Actor.CODE,
                item_ref=f"application:{app.id}",
                data={
                    "change": "stage_kept",
                    "why": "the owner set the stage after this email",
                    "proposed": stage,
                    "stage": app.stage,
                    "message_id": message_id[:200],
                },
            )
            return False
        owner_set = {k: v for k, v in app.owner_set.items() if k != "stage"}
        brain.conn.execute(
            "UPDATE applications SET stage = ?, owner_set = ?, updated_at = ? WHERE id = ?",
            (stage, json.dumps(owner_set, sort_keys=True), now_iso(), app.id),
        )
        brain.conn.execute(
            "UPDATE application_emails SET stage_before = ?, stage_after = ?, stage_by = 'model' "
            "WHERE message_id = ?",
            (app.stage, stage, message_id),
        )
        brain.log(
            run,
            LogKind.MEMORY_CHANGE,
            Actor.HUGO,
            item_ref=f"application:{app.id}",
            data={
                "change": "stage_moved",
                "from": app.stage,
                "to": stage,
                "message_id": message_id[:200],
            },
        )
    return True


def set_mail_status(
    brain: Brain, run: Run, message_id: str, status: str, *, decided_by: str, log: bool = True
) -> None:
    with brain.transaction():
        brain.conn.execute(
            "INSERT INTO job_mail (message_id, status, decided_by, run_id, updated_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT (message_id) DO UPDATE SET "
            "status = excluded.status, decided_by = excluded.decided_by, "
            "run_id = excluded.run_id, updated_at = excluded.updated_at",
            (message_id, status, decided_by, run.id, now_iso()),
        )
        if log:
            actor = {"owner": Actor.OWNER, "model": Actor.HUGO}.get(decided_by, Actor.CODE)
            brain.log(
                run,
                LogKind.CORRECTION if actor is Actor.OWNER else LogKind.MEMORY_CHANGE,
                actor,
                item_ref=f"mail:{message_id[:190]}",
                data={"change": "job_mail", "status": status},
            )


# --- the owner's edits ---------------------------------------------------------------------


def owner_edit(brain: Brain, run: Run, app_id: int, **fields: str | None) -> Application:
    """Set fields as the owner. Each one set is recorded as the owner's, so it wins."""
    app = live_application(brain, app_id)
    changes: dict[str, Any] = {}
    for name, value in fields.items():
        if value is None:
            continue
        if name == "company":
            changes[name] = check_text(value, MAX_COMPANY, "a company")
        elif name == "role":
            changes[name] = check_text(value, MAX_ROLE, "a role", empty_ok=True)
        elif name == "stage":
            changes[name] = check_stage(value)
        elif name == "next_step_due":
            changes[name] = check_due(value) if value.strip() else None
        elif name == "notes":
            changes[name] = check_text(value, MAX_NOTES, "notes", empty_ok=True)
        else:
            raise JobsError(f"{name} is not a field the owner sets")
    changes = {k: v for k, v in changes.items() if getattr(app, k) != v}
    if not changes:
        raise JobsError("nothing to change")
    owner_set = dict(app.owner_set)
    owner_set.update({name: now_iso() for name in changes})
    with brain.transaction():
        sets = ", ".join(f"{name} = ?" for name in changes)
        brain.conn.execute(
            f"UPDATE applications SET {sets}, owner_set = ?, updated_at = ? WHERE id = ?",
            (*changes.values(), json.dumps(owner_set, sort_keys=True), now_iso(), app.id),
        )
        brain.log(
            run,
            LogKind.CORRECTION,
            Actor.OWNER,
            item_ref=f"application:{app.id}",
            data={
                "change": "application_edited",
                "fields": sorted(changes),
                **{
                    f"new_{k}": (v[:MAX_LOGGED] if isinstance(v, str) else v)
                    for k, v in changes.items()
                    if k != "notes"
                },
                # what `undo_stage` puts back
                **(
                    {"old_stage": app.stage, "old_stage_set": app.owner_set.get("stage")}
                    if "stage" in changes
                    else {}
                ),
            },
        )
    return application(brain, app.id)


def undo_stage(brain: Brain, run: Run, app_id: int) -> Application:
    """Take back the owner's last stage change, as if it never was: whose word the stage was
    comes back too, so an email from before it can still move the application. Refused once the
    stage has changed again, or was already put back."""
    app = live_application(brain, app_id)
    with brain.transaction():
        row = brain.conn.execute(
            "SELECT data FROM raw_log WHERE item_ref = ? AND kind = ? "
            "AND (json_extract(data, '$.old_stage') IS NOT NULL "
            "OR json_extract(data, '$.change') = 'stage_undone') ORDER BY id DESC LIMIT 1",
            (f"application:{app.id}", LogKind.CORRECTION),
        ).fetchone()
        last = json.loads(row["data"]) if row else {}
        if last.get("new_stage") != app.stage or "stage" not in app.owner_set:
            raise JobsError("there is no stage change to undo")
        owner_set = {k: v for k, v in app.owner_set.items() if k != "stage"}
        if last["old_stage_set"]:
            owner_set["stage"] = last["old_stage_set"]
        brain.conn.execute(
            "UPDATE applications SET stage = ?, owner_set = ?, updated_at = ? WHERE id = ?",
            (last["old_stage"], json.dumps(owner_set, sort_keys=True), now_iso(), app.id),
        )
        brain.log(
            run,
            LogKind.CORRECTION,
            Actor.OWNER,
            item_ref=f"application:{app.id}",
            data={"change": "stage_undone", "from": app.stage, "to": last["old_stage"]},
        )
    return application(brain, app.id)


# --- what CareerOps reports ----------------------------------------------------------------


@dataclass(frozen=True)
class ReportedMove:
    """The stage change CareerOps last made to an application, while nothing has changed it
    since: what the board shows as the reason, and what Undo takes back."""

    before: str | None  # None when it added the application
    question: int  # the owner's question it answered


def report_job(
    brain: Brain, run: Run, *, company: str, role: str, stage: str, question: int
) -> tuple[Application, str | None, str]:
    """Bring the board in line with one job CareerOps reported. Returns the application, the
    stage it was at (None if it is new), and `added`, `moved`, `same`, or `kept`. It only ever
    moves an application on, and never one whose stage the owner set."""
    app = _reported(brain, company, role)
    if app is None:
        with brain.transaction():
            app_id = create(
                brain,
                run,
                company=company,
                role=role,
                stage=stage,
                source="careerops",
                first_seen=now_iso(),
                actor=Actor.CODE,
                question=question,
            )
        return application(brain, app_id), None, "added"
    check_stage(stage)
    if stage == app.stage:
        return app, app.stage, "same"
    if "stage" in app.owner_set:
        return app, app.stage, "kept"
    ended = app.stage != LEAD and not app.open
    if ended or BOARD_STAGES.index(stage) < BOARD_STAGES.index(app.stage):
        return app, app.stage, "same"  # an older picture of it than the board has
    with brain.transaction():
        brain.conn.execute(
            "UPDATE applications SET stage = ?, last_activity = ?, updated_at = ? WHERE id = ?",
            (stage, now_iso(), now_iso(), app.id),
        )
        brain.log(
            run,
            LogKind.MEMORY_CHANGE,
            Actor.CODE,
            item_ref=f"application:{app.id}",
            data={
                "change": "stage_moved",
                "from": app.stage,
                "to": stage,
                "by": "careerops",
                "question": question,
            },
        )
    return application(brain, app.id), app.stage, "moved"


def _reported(brain: Brain, company: str, role: str) -> Application | None:
    """The application a reported job is: the same company, and one role's words all in the
    other's, so "Software Engineer" is "Software Engineer, New Grad". None unless exactly one
    fits best, as moving the wrong one is worse than a second card."""
    at = [a for a in applications(brain) if _plain(a.company) == _plain(company)]
    exact = [a for a in at if _plain(a.role) == _plain(role)][:1]
    said = set(_plain(role).split())
    near = [a for a in at if said <= (own := set(_plain(a.role).split())) or own <= said]
    fits = exact or near
    return fits[0] if len(fits) == 1 else None


def _plain(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def reported_move(brain: Brain, app_id: int) -> ReportedMove | None:
    row = brain.conn.execute(
        "SELECT data FROM raw_log WHERE item_ref = ? AND (json_extract(data, '$.change') IN "
        "('application_added', 'stage_moved', 'stage_undone', 'report_undone') "
        "OR json_extract(data, '$.new_stage') IS NOT NULL) ORDER BY id DESC LIMIT 1",
        (f"application:{app_id}",),
    ).fetchone()
    last = json.loads(row["data"]) if row else {}
    if last.get("by") != "careerops":
        return None
    return ReportedMove(last.get("from"), int(last["question"]))


def undo_report(brain: Brain, run: Run, app_id: int, *, question: int) -> Application:
    """Take back what CareerOps' answer to `question` did to an application. One it added goes
    to Closed, so the board remembers it. The stage is the owner's from then on, so no report
    repeats it."""
    app = live_application(brain, app_id)
    with brain.transaction():
        last = reported_move(brain, app.id)
        if last is None or last.question != question:
            raise JobsError("it has changed again since")
        back = last.before or "closed"
        owner_set = {**app.owner_set, "stage": now_iso()}
        brain.conn.execute(
            "UPDATE applications SET stage = ?, owner_set = ?, updated_at = ? WHERE id = ?",
            (back, json.dumps(owner_set, sort_keys=True), now_iso(), app.id),
        )
        brain.log(
            run,
            LogKind.CORRECTION,
            Actor.OWNER,
            item_ref=f"application:{app.id}",
            data={"change": "report_undone", "from": app.stage, "to": back},
        )
    return application(brain, app.id)


def owner_link(brain: Brain, run: Run, app_id: int, *, message_id: str) -> None:
    """The owner links an email, moving it from any other application. Sender and date come
    from the message ledger when it knows the email."""
    app = live_application(brain, app_id)
    row = brain.conn.execute(
        "SELECT sender, sent_at FROM messages WHERE message_id = ? ORDER BY id DESC LIMIT 1",
        (message_id,),
    ).fetchone()
    with brain.transaction():
        current = link_of(brain, message_id)
        if current is not None:
            if live_application(brain, current.application_id).id == app.id:
                raise JobsError(f"that email is already linked to application {app.id}")
            brain.conn.execute("DELETE FROM application_emails WHERE message_id = ?", (message_id,))
        link(
            brain,
            run,
            app.id,
            message_id=message_id,
            sender=(row["sender"] if row else "") or (current.sender if current else ""),
            sent_at=(row["sent_at"] if row else "") or (current.sent_at if current else ""),
            linked_by="owner",
            actor=Actor.OWNER,
        )


def owner_unlink(brain: Brain, run: Run, *, message_id: str) -> int:
    """The owner takes an email off its application; tracking never links it again."""
    current = link_of(brain, message_id)
    if current is None:
        raise JobsError("that email is not linked to an application")
    with brain.transaction():
        brain.conn.execute("DELETE FROM application_emails WHERE message_id = ?", (message_id,))
        _recount_activity(brain, current.application_id)
        set_mail_status(brain, run, message_id, "owner_unlinked", decided_by="owner", log=False)
        brain.log(
            run,
            LogKind.CORRECTION,
            Actor.OWNER,
            item_ref=f"application:{current.application_id}",
            data={"change": "email_unlinked", "message_id": message_id[:200]},
        )
    return current.application_id


def owner_merge(brain: Brain, run: Run, keep: int, gone: int) -> Application:
    """Merge application `gone` into `keep`: its emails move, and it is kept as merged."""
    kept, merged = live_application(brain, keep), live_application(brain, gone)
    if kept.id == merged.id:
        raise JobsError("an application cannot be merged into itself")
    with brain.transaction():
        moved = brain.conn.execute(
            "UPDATE application_emails SET application_id = ? WHERE application_id = ?",
            (kept.id, merged.id),
        ).rowcount
        brain.conn.execute(
            "UPDATE applications SET merged_into = ?, updated_at = ? WHERE id = ?",
            (kept.id, now_iso(), merged.id),
        )
        brain.conn.execute(
            "UPDATE applications SET first_seen = min(first_seen, ?), "
            "last_activity = max(last_activity, ?), updated_at = ? WHERE id = ?",
            (merged.first_seen, merged.last_activity, now_iso(), kept.id),
        )
        brain.log(
            run,
            LogKind.CORRECTION,
            Actor.OWNER,
            item_ref=f"application:{kept.id}",
            data={"change": "application_merged", "merged": merged.id, "emails": moved},
        )
    return application(brain, kept.id)


def _recount_activity(brain: Brain, app_id: int) -> None:
    row = brain.conn.execute(
        "SELECT max(sent_at) AS last FROM application_emails WHERE application_id = ?", (app_id,)
    ).fetchone()
    app = application(brain, app_id)
    last = max(row["last"] or app.first_seen, app.first_seen)
    brain.conn.execute(
        "UPDATE applications SET last_activity = ?, updated_at = ? WHERE id = ?",
        (last, now_iso(), app_id),
    )


def utc(text: str) -> str:
    """An ISO 8601 time as UTC with a Z, so stored times compare as text; "" if unreadable."""
    try:
        moment = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return iso(moment)


def _after(first: str, second: str) -> bool:
    """Whether ISO time `first` is later than `second`."""
    return bool(utc(first)) and utc(first) > utc(second)


def _application(row: sqlite3.Row) -> Application:
    return Application(
        id=row["id"],
        company=row["company"],
        role=row["role"],
        stage=row["stage"],
        source=row["source"],
        first_seen=row["first_seen"],
        last_activity=row["last_activity"],
        next_step_due=row["next_step_due"],
        notes=row["notes"],
        owner_set=json.loads(row["owner_set"]),
        merged_into=row["merged_into"],
        updated_at=row["updated_at"],
    )


def _linked(row: sqlite3.Row) -> LinkedEmail:
    return LinkedEmail(
        application_id=row["application_id"],
        message_id=row["message_id"],
        sender=row["sender"],
        sent_at=row["sent_at"],
        linked_by=row["linked_by"],
        stage_before=row["stage_before"],
        stage_after=row["stage_after"],
        stage_by=row["stage_by"],
        linked_at=row["linked_at"],
    )
