"""What The Hub shows, read from `state.db` by code. Nothing here calls the model or the mail
server, and nothing here changes anything: approving, rejecting, and corrections go through
`runtime/actions.py` and `learn/corrections.py`, from `server.py`.

Senders and subjects come from email headers, so they are untrusted text: the page escapes
every one of them.
"""

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from hugo.board.worklog import Done, work_log
from hugo.brain.health import ModelHealth, model_health
from hugo.brain.mailstate import ACCOUNT
from hugo.brain.store import Brain
from hugo.config import MoneyConfig
from hugo.jobsearch.store import LEAD, STAGES, ReportedMove, applications, reported_move
from hugo.money.view import MoneyPage
from hugo.money.view import money as money_view
from hugo.notes.store import proposals
from hugo.runtime.clock import iso, parse_iso
from hugo.runtime.scheduler import MONEY_DAILY_TIMER, NIGHTLY_TIMER
from hugo.runtime.store import lease, lease_is_dead, timer

TRIAGE_SKILL = "yahoo-triage"
NEEDS_DAYS = 14  # how long an email Hugo could not decide stays on the deck
MAX_ROWS = 200
RESCUED = "Hugo/Rescued"


@dataclass(frozen=True)
class MailRow:
    """One email a triage run decided: headers and Hugo's answer, never a body."""

    id: int
    folder: str
    uidvalidity: int
    uid: int
    sender: str
    subject: str
    label: str | None
    status: str  # labelled, needs_owner, or model_error
    decided_by: str
    planned_folder: str | None
    moved_to: str | None
    updated_at: str
    run_id: str
    sender_name: str = ""
    excerpt: str | None = None  # None for rows from before the ledger kept one

    @property
    def ref(self) -> str:
        return f"yahoo:{self.folder}:{self.uidvalidity}:{self.uid}"

    @property
    def needs_owner(self) -> bool:
        return self.status != "labelled"


@dataclass(frozen=True)
class TriageRun:
    id: str
    started_at: str
    finished_at: str | None
    dry_run: bool
    status: str
    rows: list[MailRow]

    @property
    def seconds(self) -> int | None:
        if not self.finished_at:
            return None
        return int((parse_iso(self.finished_at) - parse_iso(self.started_at)).total_seconds())

    @property
    def labels(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for row in self.rows:
            if not row.needs_owner and row.label:
                counts[row.label] = counts.get(row.label, 0) + 1
        return counts

    @property
    def sent_to_owner(self) -> int:
        return sum(1 for row in self.rows if row.needs_owner)

    @property
    def moved(self) -> int:
        return sum(1 for row in self.rows if row.moved_to)


@dataclass(frozen=True)
class Decision:
    """One card on the Decisions deck. `key` names it in a URL: `a12` is pending action 12,
    `m40` the email with ledger id 40 that Hugo could not decide, `e3` a stuck job."""

    key: str
    kind: str  # move, label, or stuck
    at: str
    sender: str = ""
    sender_name: str = ""
    subject: str = ""
    excerpt: str | None = None
    folder: str = ""
    target: str = ""
    label: str | None = None
    decided_by: str = "none"
    status: str = ""  # the email's ledger status, or the job's kind
    attempts: int = 0
    error: str | None = None


@dataclass(frozen=True)
class Job:
    id: int
    company: str
    role: str
    stage: str
    first_seen: str
    last_activity: str
    next_step_due: str | None
    days_quiet: int  # whole days since the last news, in the owner's time zone
    days_to_next: int | None  # whole days until the next step; negative when overdue
    reported: ReportedMove | None = None  # CareerOps put it where it is


@dataclass
class Jobs:
    open: list[Job] = field(default_factory=list)  # most advanced stage first
    past: list[Job] = field(default_factory=list)  # ended ones, the latest news first
    leads: list[Job] = field(default_factory=list)  # found and not applied for, newest first
    quiet_days: int = 14

    @property
    def ended(self) -> int:
        return len(self.past)

    @property
    def overdue(self) -> list[Job]:
        return [j for j in self.open if j.days_to_next is not None and j.days_to_next < 0]

    @property
    def quiet(self) -> list[Job]:
        return sorted(
            (j for j in self.open if j.days_quiet >= self.quiet_days),
            key=lambda j: (-j.days_quiet, j.id),
        )

    @property
    def upcoming(self) -> list[Job]:
        return sorted(
            (j for j in self.open if j.days_to_next is not None and j.days_to_next >= 0),
            key=lambda j: (j.days_to_next or 0, j.id),
        )

    @property
    def attention(self) -> list[Job]:
        """Open applications that need a look: overdue first, then the quiet ones."""
        seen = {j.id for j in self.overdue}
        return self.overdue + [j for j in self.quiet if j.id not in seen]


# What can wait on the owner, most pressing first: what may be lost, what only the owner can
# answer, what broke, what is late, then what can wait.
WAITING_KINDS = ("rescue", "label", "stuck", "late", "move", "quiet")


@dataclass(frozen=True)
class Waiting:
    """One line of "Waiting on you", with the moment it started waiting."""

    at: str
    area: str  # email, jobs, or runtime
    title: str
    detail: str
    href: str
    kind: str  # one of WAITING_KINDS
    # An email's line, field by field, so Ask Hugo's reply can tell its sender's own text
    # (display name, subject) from code's words (`screens/provenance.py`); `action` is code's.
    action: str = ""
    sender: str = ""
    sender_name: str = ""
    subject: str = ""
    # A job's line likewise: its company and role were quoted from an email.
    company: str = ""
    role: str = ""


@dataclass
class Hub:
    run: TriageRun | None
    decisions: list[Decision]
    jobs: Jobs
    waiting: list[Waiting]
    running: int  # events the worker is running now
    worker_alive: bool
    next_triage: str | None
    unseen: int  # notifications the owner has not acknowledged
    money: MoneyPage = field(default_factory=MoneyPage)
    next_money: str | None = None  # the money-daily timer's next run, when it is active
    model: ModelHealth | None = None  # the last model check, as the model client recorded it
    busy: tuple[str, ...] = ()  # the kinds of the events the worker is running now
    done: list[Done] = field(default_factory=list)  # Hugo's recent work, newest first
    note_proposals: int = 0  # lines for the owner's notes that wait to be kept or dismissed

    def needs(self, desk: str) -> int:
        """What waits on the owner at a desk: Email's decisions on mail, Jobs' follow-ups, and
        on Decisions everything; Money asks nothing of the owner yet. The rail's badge, the
        desk's header, and Home's card all show this one number, so they never disagree."""
        if desk == "email":
            return sum(1 for d in self.decisions if d.kind in ("move", "label"))
        if desk == "jobs":
            return len(self.jobs.attention)
        if desk == "notes":
            return self.note_proposals
        if desk == "decisions":
            return len(self.decisions)
        return 0


def sender_parts(name: str, address: str) -> tuple[str, str]:
    """The display name worth showing beside `address`, and the address: the name is dropped
    when it only repeats the address."""
    name = name.strip()
    return ("" if name.lower() == address.lower() else name), address


def sender_label(name: str, address: str) -> str:
    """ "Name <address>" when the sender has a display name, else the address."""
    name, address = sender_parts(name, address)
    if not address:
        return name or "(no sender)"
    return f"{name} <{address}>" if name else address


def hub(
    brain: Brain,
    *,
    zone: ZoneInfo,
    now: datetime,
    quiet_days: int = 14,
    later: list[str] | None = None,
    money_settings: MoneyConfig | None = None,
) -> Hub:
    """Everything the pages show, read once per request."""
    run = last_triage_run(brain)
    decks = decisions(brain, now=now, later=later or [])
    jobs = job_search(brain, zone=zone, now=now, quiet_days=quiet_days)
    conn = brain.conn
    busy = tuple(row[0] for row in conn.execute("SELECT kind FROM events WHERE status = 'running'"))
    current = lease(brain)
    nightly = timer(brain, NIGHTLY_TIMER)
    prices = timer(brain, MONEY_DAILY_TIMER)
    unseen = conn.execute(
        "SELECT count(*) FROM outbox WHERE acked_at IS NULL AND status = 'pending'"
    ).fetchone()[0]
    return Hub(
        run=run,
        decisions=decks,
        jobs=jobs,
        waiting=waiting(decks, jobs),
        running=len(busy),
        worker_alive=current is not None and lease_is_dead(current, now=now) is None,
        next_triage=nightly.next_due
        if nightly is not None and nightly.status == "active"
        else None,
        unseen=int(unseen),
        money=money_view(brain, zone=zone, now=now, settings=money_settings),
        next_money=prices.next_due if prices is not None and prices.status == "active" else None,
        model=model_health(conn),
        busy=busy,
        done=work_log(conn),
        note_proposals=proposals(brain),
    )


def last_triage_run(brain: Brain) -> TriageRun | None:
    """The newest triage run that decided at least one email still in the ledger."""
    row = brain.conn.execute(
        "SELECT r.* FROM runs r WHERE r.skill = ? AND EXISTS "
        "(SELECT 1 FROM messages m WHERE m.run_id = r.id) "
        "ORDER BY r.started_at DESC, r.rowid DESC LIMIT 1",
        (TRIAGE_SKILL,),
    ).fetchone()
    if row is None:
        return None
    rows = [
        _mail(m)
        for m in brain.conn.execute(
            "SELECT * FROM messages WHERE account = ? AND run_id = ? "
            "ORDER BY updated_at DESC, id DESC LIMIT ?",
            (ACCOUNT, row["id"], MAX_ROWS),
        )
    ]
    return TriageRun(
        id=row["id"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        dry_run=bool(row["dry_run"]),
        status=row["status"],
        rows=rows,
    )


def mail_row(brain: Brain, message_id: int) -> MailRow | None:
    row = brain.conn.execute(
        "SELECT * FROM messages WHERE id = ? AND account = ?", (message_id, ACCOUNT)
    ).fetchone()
    return _mail(row) if row is not None else None


def decisions(brain: Brain, *, now: datetime, later: list[str]) -> list[Decision]:
    """The deck: pending moves and emails Hugo could not decide, newest first, then stuck jobs.
    Cards the owner put off with Later go to the back, in the order they were put off."""
    conn = brain.conn
    cards: list[Decision] = []
    for row in conn.execute(
        "SELECT a.id, a.folder, a.target, a.label, a.created_at, "
        "coalesce(m.sender, '') AS sender, coalesce(m.subject, '') AS subject, "
        "coalesce(m.sender_name, '') AS sender_name, m.excerpt, "
        "coalesce(m.decided_by, 'none') AS decided_by "
        "FROM pending_actions a LEFT JOIN messages m ON m.account = a.account "
        "AND m.folder = a.folder AND m.uidvalidity = a.uidvalidity AND m.uid = a.uid "
        "WHERE a.status = 'pending' AND a.expires_at > ? ORDER BY a.id LIMIT ?",
        (iso(now), MAX_ROWS),
    ):
        cards.append(
            Decision(
                key=f"a{row['id']}",
                kind="move",
                at=row["created_at"],
                sender=row["sender"],
                sender_name=row["sender_name"],
                subject=row["subject"],
                excerpt=row["excerpt"],
                folder=row["folder"],
                target=row["target"],
                label=row["label"],
                decided_by=row["decided_by"],
            )
        )
    for row in conn.execute(
        "SELECT m.* FROM messages m WHERE m.account = ? "
        "AND m.status IN ('needs_owner', 'model_error') AND m.moved_to IS NULL "
        "AND m.updated_at >= ? AND NOT EXISTS (SELECT 1 FROM corrections c "
        "WHERE c.source = 'owner' AND c.folder = m.folder AND c.uidvalidity = m.uidvalidity "
        "AND c.uid = m.uid AND c.at >= m.updated_at) ORDER BY m.updated_at, m.id LIMIT ?",
        (ACCOUNT, iso(now - timedelta(days=NEEDS_DAYS)), MAX_ROWS),
    ):
        mail = _mail(row)
        cards.append(
            Decision(
                key=f"m{mail.id}",
                kind="label",
                at=mail.updated_at,
                sender=mail.sender,
                sender_name=mail.sender_name,
                subject=mail.subject,
                excerpt=mail.excerpt,
                folder=mail.folder,
                status=mail.status,
            )
        )
    cards.sort(key=lambda d: d.at)
    for row in conn.execute(
        "SELECT id, kind, attempts, last_error, updated_at FROM events "
        "WHERE status = 'needs_owner' ORDER BY id LIMIT ?",
        (MAX_ROWS,),
    ):
        cards.append(
            Decision(
                key=f"e{row['id']}",
                kind="stuck",
                at=row["updated_at"],
                status=row["kind"],
                attempts=row["attempts"],
                error=row["last_error"],
            )
        )
    put_off = {key: index for index, key in enumerate(later)}
    return sorted(cards, key=lambda d: put_off.get(d.key, -1))


def job_search(brain: Brain, *, zone: ZoneInfo, now: datetime, quiet_days: int) -> Jobs:
    """Open applications by stage, most advanced first, from the jobs tables."""
    result = Jobs(quiet_days=quiet_days)
    today = now.astimezone(zone).date()
    order = {stage: index for index, stage in enumerate(STAGES)}
    for app in applications(brain):
        last = parse_iso(app.last_activity).astimezone(zone).date()
        due = date.fromisoformat(app.next_step_due) if app.next_step_due else None
        (result.open if app.open else result.leads if app.stage == LEAD else result.past).append(
            Job(
                id=app.id,
                company=app.company,
                role=app.role,
                stage=app.stage,
                first_seen=app.first_seen,
                last_activity=app.last_activity,
                next_step_due=app.next_step_due,
                days_quiet=(today - last).days,
                days_to_next=None if due is None else (due - today).days,
                reported=reported_move(brain, app.id),
            )
        )
    result.open.sort(key=lambda j: (-order[j.stage], j.id))
    return result


def waiting(decks: list[Decision], jobs: Jobs) -> list[Waiting]:
    """Decisions and job follow-ups, newest first."""
    items: list[Waiting] = []
    for card in decks:
        if card.kind == "move":
            verb = "Rescue" if card.target == RESCUED else "Move"
            where = " from spam" if card.target == RESCUED else f" to {card.target}"
            title = f"{verb} {sender_label(card.sender_name, card.sender)}{where}"
            name, address = sender_parts(card.sender_name, card.sender)
            items.append(
                Waiting(
                    card.at,
                    "email",
                    title,
                    card.subject,
                    f"/decisions?d={card.key}",
                    "rescue" if card.target == RESCUED else "move",
                    action=f"A move{where} to approve",
                    sender=address,
                    sender_name=name,
                    subject=card.subject,
                )
            )
        elif card.kind == "label":
            why = (
                "Hugo couldn't decide after its checks"
                if card.status == "needs_owner"
                else "The model could not be reached"
            )
            name, address = sender_parts(card.sender_name, card.sender)
            items.append(
                Waiting(
                    card.at,
                    "email",
                    f"{sender_label(card.sender_name, card.sender)}, "
                    f"{card.subject or '(no subject)'}",
                    why,
                    f"/decisions?d={card.key}",
                    "label",
                    action="An email to label: "
                    + (
                        "I couldn't decide after my checks"
                        if card.status == "needs_owner"
                        else "the model could not be reached"
                    ),
                    sender=address,
                    sender_name=name,
                    subject=card.subject or "",
                )
            )
        else:
            items.append(
                Waiting(
                    card.at,
                    "runtime",
                    f"{JOB_NAMES.get(card.status, card.status)} kept failing",
                    f"Tried {card.attempts} times",
                    f"/decisions?d={card.key}",
                    "stuck",
                )
            )
    for job in jobs.attention:
        if job.days_to_next is not None and job.days_to_next < 0:
            kind, late = "late", -job.days_to_next
            action = f"next step {late} day{'s' if late != 1 else ''} overdue"
            title = f"{job.company}: {action}"
            at = job.next_step_due or job.last_activity
        else:
            kind = "quiet"
            action = f"quiet for {job.days_quiet} days"
            title = f"{job.company} has been {action}"
            at = job.last_activity
        detail = ", ".join(p for p in (job.role, f"{STAGE_WORDS[job.stage]}") if p)
        items.append(
            Waiting(
                at,
                "jobs",
                title,
                detail,
                "/jobs",
                kind,
                action=f"{STAGE_WORDS[job.stage]}, {action}",
                company=job.company,
                role=job.role,
            )
        )
    return sorted(items, key=lambda w: _sortable(w.at), reverse=True)


JOB_NAMES = {
    "triage_nightly": "Nightly triage",
    "new_mail": "New-mail check",
    "action_approved": "Approved move",
    "discord_reaction": "Discord reaction",
    "application_followup": "Application follow-up",
    "money_daily": "Daily money update",
    "money_brief": "Morning brief",
    "notes_nightly": "Notes",
    "point_screen": "Show me where",
    "do_task": "Do it for me",
    "ask_question": "Ask Hugo question",
}
STAGE_WORDS = {
    "applied": "applied",
    "screening": "screening",
    "interviewing": "interviewing",
    "offer": "offer",
}


def _sortable(text: str) -> str:
    """A stored time or a bare date, comparable as text in UTC."""
    if len(text) == 10:
        return f"{text}T00:00:00Z"
    try:
        return iso(parse_iso(text))
    except ValueError:
        return text


def _mail(row: sqlite3.Row) -> MailRow:
    return MailRow(
        id=row["id"],
        folder=row["folder"],
        uidvalidity=row["uidvalidity"],
        uid=row["uid"],
        sender=row["sender"],
        subject=row["subject"],
        label=row["label"],
        status=row["status"],
        decided_by=row["decided_by"],
        planned_folder=row["planned_folder"],
        moved_to=row["moved_to"],
        updated_at=row["updated_at"],
        run_id=row["run_id"],
        sender_name=row["sender_name"],
        excerpt=row["excerpt"],
    )
