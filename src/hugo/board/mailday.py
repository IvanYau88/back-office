"""One day's email on The Hub (`/email?day=2026-12-29`): what Hugo judged important, what it did
not, and what it has not sorted yet, with the number of each.

The labels come from the message ledger as it is now, so an email that is sorted later moves
to its place. Which emails arrived comes from `mail/received.py`'s stored list for the day;
without one, only sorted mail is known, and the page says so.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from hugo.board.page import LABEL_NAMES, Context, _e, _plural, clock, shell
from hugo.board.views import Hub, sender_parts
from hugo.brain.mailstate import ACCOUNT
from hugo.brain.store import Brain
from hugo.mail.received import ReceivedDay
from hugo.runtime.clock import iso, parse_iso


@dataclass(frozen=True)
class DayMail:
    id: int | None  # the ledger id; None when Hugo has not looked at the email
    at: str
    sender: str
    sender_name: str
    subject: str
    in_spam: bool
    label: str | None  # None when it is not sorted
    by_owner: bool  # the owner corrected Hugo's label to this one
    undecided: str  # why a looked-at email has no label, else ""


@dataclass(frozen=True)
class MailDay:
    day: date
    emails: list[DayMail]  # newest first
    checked_at: str | None  # when the mailbox was read for this day

    @property
    def important(self) -> list[DayMail]:
        return [m for m in self.emails if m.label == "important"]

    @property
    def other(self) -> list[DayMail]:
        return [m for m in self.emails if m.label not in (None, "important")]

    @property
    def unsorted(self) -> list[DayMail]:
        return [m for m in self.emails if m.label is None]


def parse_day(text: str | None) -> date | None:
    try:
        return date.fromisoformat(text) if text else None
    except ValueError:
        return None


def mail_day(brain: Brain, day: date, zone: ZoneInfo, received: ReceivedDay | None) -> MailDay:
    """The day's emails: the stored arrivals, and sorted mail that has since left its folder,
    which counts on the day its sender dated it. The owner's own label wins over Hugo's."""
    arrived = {(m.folder, m.uidvalidity, m.uid): m for m in (received.emails if received else [])}
    # Sent times are stored with their own offsets, so SQL narrows by when Hugo looked and
    # code compares the times.
    since = iso(datetime.combine(day, time(0), zone) - timedelta(days=1))
    rows = brain.conn.execute(
        "SELECT m.*, (SELECT c.label FROM corrections c WHERE c.source = 'owner' "
        "AND c.folder = m.folder AND c.uidvalidity = m.uidvalidity AND c.uid = m.uid "
        "ORDER BY c.id DESC LIMIT 1) AS owner_label FROM messages m "
        "WHERE m.account = ? AND m.updated_at >= ?",
        (ACCOUNT, since),
    ).fetchall()
    here: list[tuple[str, DayMail]] = []
    left: dict[str, DayMail] = {}  # sorted, and no longer where Hugo saw them, by Message-ID
    for row in rows:
        mail = arrived.pop((row["folder"], row["uidvalidity"], row["uid"]), None)
        at = mail.received_at if mail else _sent(row["sent_at"]) or row["updated_at"]
        if mail is None and parse_iso(at).astimezone(zone).date() != day:
            continue
        label = row["owner_label"] or (row["label"] if row["status"] == "labelled" else None)
        why = "Hugo was unsure" if row["status"] == "needs_owner" else "the model was down"
        email = DayMail(
            id=row["id"],
            at=at,
            sender=row["sender"],
            sender_name=row["sender_name"],
            subject=row["subject"],
            in_spam=bool(row["in_spam"]),
            label=label,
            by_owner=row["owner_label"] is not None,
            undecided="" if label else why,
        )
        if mail is None:
            left[row["message_id"] or f"no id {row['id']}"] = email
        else:
            here.append((row["message_id"], email))
    sorted_ids = {message_id for message_id, _ in here}
    for new in arrived.values():
        # Moved since it was sorted: the same email under a new UID keeps its label.
        moved = left.pop(new.message_id, None) if new.message_id else None
        here.append(
            (
                new.message_id,
                moved
                or DayMail(
                    id=None,
                    at=new.received_at,
                    sender=new.sender,
                    sender_name=new.sender_name,
                    subject=new.subject,
                    in_spam=new.in_spam,
                    label=None,
                    by_owner=False,
                    undecided="",
                ),
            )
        )
    emails = [email for _, email in here]
    emails += [email for message_id, email in left.items() if message_id not in sorted_ids]
    emails.sort(key=lambda m: parse_iso(m.at), reverse=True)
    return MailDay(day, emails, received.checked_at if received else None)


def _sent(text: str) -> str | None:
    """A Date header as triage stored it, in UTC, or None when it is missing. A header without
    an offset means UTC (RFC 5322's -0000)."""
    try:
        at = datetime.fromisoformat(text)
    except ValueError:
        return None
    return iso(at if at.tzinfo else at.replace(tzinfo=ZoneInfo("UTC")))


def mail_day_page(data: Hub, ctx: Context, shown: MailDay) -> str:
    total = len(shown.emails)
    lead = (
        f"{_plural(total, 'email')} received: {len(shown.important)} important, "
        f"{len(shown.other)} not important, {len(shown.unsorted)} not sorted yet"
    )
    if shown.checked_at is None:
        note = "The mailbox was not checked for this day, so mail Hugo has not sorted is missing"
    else:
        note = f"Mailbox last checked {clock(shown.checked_at, ctx)}"
    main = (
        f"<h1>{_e(shown.day.strftime('%A, %B %-d'))}</h1>{day_links(ctx, last_sort=True)}"
        f'<p class="lead">{_e(lead)}</p><div class="mday">'
        + _section("important", "Important", shown.important, ctx)
        + _section("other", "Not important", shown.other, ctx)
        + _section("unsorted", "Not sorted yet", shown.unsorted, ctx)
        + f'</div><p class="fine">{_e(note)}</p>'
    )
    return shell("Email - The Hub", "email", data, ctx, main)


def day_links(ctx: Context, *, last_sort: bool = False) -> str:
    """The way to the last two days, and from a day back to the last sort."""
    today = ctx.now.astimezone(ctx.zone).date()
    links = "".join(
        f'<a href="/email?day={d.isoformat()}">{name}</a>'
        for name, d in (("Today", today), ("Yesterday", today - timedelta(days=1)))
    )
    if last_sort:
        links += '<a href="/email">Last sort</a>'
    return f'<nav class="mday-nav" aria-label="Email by day">{links}</nav>'


def _section(key: str, title: str, emails: list[DayMail], ctx: Context) -> str:
    rows = "".join(_row(m, ctx) for m in emails)
    body = f'<div class="qlist">{rows}</div>' if rows else '<p class="empty pad">None.</p>'
    return (
        f'<section class="sheet" aria-labelledby="{key}-h"><div class="sheet-head">'
        f'<h2 id="{key}-h">{title}</h2><span class="note">{len(emails)}</span></div>'
        f"{body}</section>"
    )


def _row(mail: DayMail, ctx: Context) -> str:
    said = LABEL_NAMES.get(mail.label or "", mail.label or "") or mail.undecided
    if mail.label == "important" and not mail.by_owner:
        said = ""  # the section's title says it
    notes = [
        said,
        "your label" if mail.by_owner else "",
        "In the spam folder" if mail.in_spam else "",
    ]
    why = " · ".join(n for n in notes if n)
    at = parse_iso(mail.at).astimezone(ctx.zone).strftime("%H:%M")
    inner = (
        f'<span class="t">{_e(sender_parts(mail.sender_name, mail.sender)[0] or mail.sender)}'
        f'</span><span class="stamp">{at}'
        f'</span><span class="s">{_e(mail.subject or "(no subject)")}</span>'
        + (f'<span class="x">{_e(why)}</span>' if why else "")
    )
    if mail.id is None:
        return f'<div class="q still">{inner}</div>'
    return f'<a class="q" href="/email?m={mail.id}">{inner}</a>'
