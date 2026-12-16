"""A made-up mailbox state for the board: tests use it, and so do the screenshots in `docs/`,
so no real email ever appears in either. Every sender and subject here is invented."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from hugo.brain.store import Actor, Brain, LogKind, RunStatus
from hugo.jobsearch import store as jobs
from hugo.runtime.clock import iso
from hugo.runtime.store import add_outbox

UIDVALIDITY = 1700000000
ZONE = ZoneInfo("America/Chicago")  # the board tests' and screenshots' time zone

# (folder, uid, sender, subject, label, status, decided_by, planned folder)
EMAILS = [
    (
        "Inbox",
        101,
        "Riverside Dental <office@riverside-dental.example>",
        "Your cleaning is booked for Thursday at 3:40 PM",
        "important",
        "labelled",
        "model",
        None,
    ),
    (
        "Inbox",
        102,
        "Maple Street Books <hello@maplestreet.example>",
        "20% off every paperback this weekend",
        "promo",
        "labelled",
        "model",
        "Hugo/Promo",
    ),
    (
        "Inbox",
        103,
        "The Weekly Fold <letters@weeklyfold.example>",
        "Issue 112: small kitchens, big ideas",
        "newsletter",
        "labelled",
        "model",
        "Hugo/Newsletters",
    ),
    (
        "Inbox",
        104,
        "Parcel Desk <updates@parceldesk.example>",
        "Your package is out for delivery",
        "notification",
        "labelled",
        "code",
        "Hugo/Notifications",
    ),
    (
        "Inbox",
        105,
        "Alex Moreno <alex.moreno@mailbox.example>",
        "Re: the lease renewal paperwork",
        None,
        "needs_owner",
        "none",
        None,
    ),
    (
        "Inbox",
        106,
        "Cityline Power <billing@cityline.example>",
        "Your December statement is ready",
        "receipts_bills",
        "labelled",
        "model",
        None,
    ),
    (
        "Bulk",
        201,
        "Trailhead Running Club <club@trailhead.example>",
        "Saturday group run moves to 8 AM",
        "social",
        "labelled",
        "model",
        "Hugo/Rescued",
    ),
    (
        "Inbox",
        107,
        "Sunny Prize Center <winner@sunny-prize.example>",
        "<script>alert('you won')</script> Claim your reward",
        "promo",
        "labelled",
        "model",
        "Hugo/Promo",
    ),
]

# (company, role, stage, days since the last news, days to the next step)
APPLICATIONS = [
    ("Northwind Traders", "Data Analyst", "interviewing", 2, 2),
    ("Contoso", "Business Analyst", "applied", 18, None),
    ("Fabrikam", "Junior Accountant", "screening", 5, -1),
    ("Litware", "", "applied", 1, None),
    ("Woodgrove Bank", "Financial Analyst, Treasury Operations", "offer", 1, 6),
    ("<b>Initech</b>", "Analyst <script>alert(1)</script>", "applied", 3, None),
    ("Tailspin Toys", "Operations Coordinator", "rejected", 9, None),
    ("Adatum", "Data Engineer", "withdrawn", 30, None),
]


def seed_jobs(brain: Brain, *, now: datetime) -> dict[str, int]:
    """Made-up applications, added the way the owner and tracking add them."""
    ids: dict[str, int] = {}
    with brain.run("jobs", dry_run=False) as run:
        for company, role, stage, quiet, next_step in APPLICATIONS:
            app_id = jobs.create(
                brain,
                run,
                company=company,
                role=role,
                stage=stage,
                source="mail",
                first_seen=iso(now - timedelta(days=quiet, hours=1)),
                actor=Actor.HUGO,
            )
            jobs.link(
                brain,
                run,
                app_id,
                message_id=f"<job{app_id}@example.invalid>",
                sender=f"talent@{company.lower().replace(' ', '')}.example",
                sent_at=iso(now - timedelta(days=quiet, hours=1)),
                linked_by="new",
                actor=Actor.HUGO,
            )
            if next_step is not None:
                local = (now + timedelta(days=next_step)).astimezone(ZONE)
                due = local.date().isoformat()
                jobs.owner_edit(brain, run, app_id, next_step_due=due)
            ids[company] = app_id
    return ids


def seed(brain: Brain, *, now: datetime) -> dict[str, int]:
    """Fill a fresh brain with the made-up state. Returns ids the tests use."""
    ids: dict[str, int] = {}
    run = brain.start_run("yahoo-triage", dry_run=True)
    conn = brain.conn
    with brain.transaction():
        for index, (folder, uid, sender, subject, label, status, by, planned) in enumerate(EMAILS):
            sent = now - timedelta(hours=3 + index)
            conn.execute(
                "INSERT INTO messages (account, folder, uidvalidity, uid, message_id, sender, "
                "sent_at, label, status, decided_by, planned_folder, run_id, updated_at, subject) "
                "VALUES ('yahoo', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    folder,
                    UIDVALIDITY,
                    uid,
                    f"<{uid}@example.invalid>",
                    sender,
                    iso(sent),
                    label,
                    status,
                    by,
                    planned,
                    run.id,
                    iso(now - timedelta(minutes=30)),
                    subject,
                ),
            )
        brain.log(
            run,
            LogKind.CHECK_FAILED,
            Actor.CODE,
            item_ref=f"yahoo:Inbox:{UIDVALIDITY}:106",
            data={"attempt": 1, "problems": 1},
        )
        for folder, uid, *_rest, planned in EMAILS:
            if planned is None:
                continue
            cursor = conn.execute(
                "INSERT INTO pending_actions (kind, account, folder, uidvalidity, uid, "
                "message_id, target, label, status, run_id, created_at, expires_at) "
                "SELECT 'move', 'yahoo', folder, uidvalidity, uid, message_id, ?, label, "
                "'pending', ?, ?, ? FROM messages WHERE folder = ? AND uid = ?",
                (
                    planned,
                    run.id,
                    iso(now - timedelta(minutes=30)),
                    iso(now + timedelta(days=7)),
                    folder,
                    uid,
                ),
            )
            ids[f"action:{uid}"] = int(cursor.lastrowid or 0)
        cursor = conn.execute(
            "INSERT INTO events (source, source_id, kind, status, attempts, last_error, run_id, "
            "created_at, not_before, updated_at, done_at) VALUES ('timer', 'drill', "
            "'new_mail', 'needs_owner', 3, 'ModelError', ?, ?, ?, ?, ?)",
            (run.id, iso(now - timedelta(hours=2)), iso(now), iso(now), iso(now)),
        )
        ids["event"] = int(cursor.lastrowid or 0)
    brain.finish_run(
        run, RunStatus.DONE, {"emails": len(EMAILS), "skipped": 0, "actions_proposed": 6}
    )
    with brain.run("runtime", dry_run=True) as other:
        ids["outbox"] = add_outbox(
            brain,
            other,
            "1 email needs you, check Hugo",
            reported=[("email_needs_owner", f"yahoo:Inbox:{UIDVALIDITY}:105", "")],
            now=now,
        )
    ids.update(seed_jobs(brain, now=now))
    return ids
