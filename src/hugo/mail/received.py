"""Which emails arrived on one day, as the mail server says: `hugo mail received`.

The message ledger only knows mail Hugo has sorted. This reads the inbox and the spam folder
read-only and keeps the day's list in `data/received/<day>.json`, so the board, which never
talks to the mail server, can show the mail that is not sorted yet beside the rest. The file
holds sender, subject and time, never a body, and stays on this machine.
"""

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from hugo.mail.imap import MailClient
from hugo.mail.message import parse_message
from hugo.runtime.clock import iso


@dataclass(frozen=True)
class ReceivedMail:
    folder: str
    uidvalidity: int
    uid: int
    received_at: str  # the server's own time of arrival, not the sender's Date header
    in_spam: bool
    message_id: str
    sender: str
    sender_name: str
    subject: str


@dataclass(frozen=True)
class ReceivedDay:
    checked_at: str
    emails: list[ReceivedMail]


def read_day(mail: MailClient, day: date, zone: ZoneInfo, *, now: datetime) -> ReceivedDay:
    """Every email that arrived on `day` in `zone` and is still in the inbox or spam folder."""
    boxes = mail.mailboxes()
    found: list[ReceivedMail] = []
    for folder in (boxes.inbox, boxes.junk):
        if folder is None:
            continue
        uidvalidity = mail.open(folder.name)
        times = {
            uid: at
            for uid, at in mail.received_since(day).items()
            if at.astimezone(zone).date() == day
        }
        for item in mail.fetch(sorted(times, reverse=True)):
            message = parse_message(item.raw)
            found.append(
                ReceivedMail(
                    folder=folder.name,
                    uidvalidity=uidvalidity,
                    uid=item.uid,
                    received_at=iso(times[item.uid]),
                    in_spam=folder is boxes.junk,
                    message_id=message.message_id,
                    sender=message.sender_address,
                    sender_name=message.sender_name,
                    subject=message.subject,
                )
            )
    return ReceivedDay(iso(now), found)


def _path(data_dir: Path, day: date) -> Path:
    return data_dir / "received" / f"{day.isoformat()}.json"


def save_day(data_dir: Path, day: date, received: ReceivedDay) -> Path:
    path = _path(data_dir, day)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent)  # mkstemp makes it owner-only
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(asdict(received), stream)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    return path


def load_day(data_dir: Path, day: date) -> ReceivedDay | None:
    """The stored list for `day`, or None when the mailbox was never read for it."""
    path = _path(data_dir, day)
    if not path.exists():
        return None
    stored = json.loads(path.read_text(encoding="utf-8"))
    return ReceivedDay(stored["checked_at"], [ReceivedMail(**e) for e in stored["emails"]])
