"""A made-up mailbox state for the board: tests use it, and so do the screenshots in `docs/`,
so no real email ever appears in either. Every sender and subject here is invented."""

from datetime import datetime, timedelta

from hugo.brain.store import Actor, Brain, LogKind, RunStatus
from hugo.runtime.clock import iso
from hugo.runtime.store import add_outbox

UIDVALIDITY = 1700000000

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
    return ids
