"""Which mail job tracking reads, and reading it, read-only.

Triage has no topic yet (`docs/roadmap.md`, "Topics for important mail"), so tracking looks at
every email the ledger has labelled important, plus every email the owner corrected to
important with the topic recruiting, and lets the match decision set aside what is not about
the job search. An email tracking already decided is never read again.

Mail is read the way triage reads it: folders opened with EXAMINE and messages fetched with
BODY.PEEK, through `GuardedIMAP`. An email no longer where the ledger saw it is skipped.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from hugo.brain.mailstate import ACCOUNT
from hugo.brain.store import Brain
from hugo.jobsearch.decide import JobMail, job_mail
from hugo.mail.imap import MailClient
from hugo.mail.message import parse_message


@dataclass(frozen=True)
class Pointer:
    folder: str
    uidvalidity: int
    uid: int
    message_id: str
    owner_marked: bool

    @property
    def ref(self) -> str:
        return f"{ACCOUNT}:{self.folder}:{self.uidvalidity}:{self.uid}"


def to_track(brain: Brain, *, limit: int = 200) -> list[Pointer]:
    """Ledger mail tracking has not decided yet, newest first."""
    rows = brain.conn.execute(
        """
        SELECT m.folder, m.uidvalidity, m.uid, m.message_id,
               EXISTS (SELECT 1 FROM corrections c WHERE c.message_id = m.message_id
                       AND c.topic = 'recruiting') AS marked
        FROM messages m
        WHERE m.account = ? AND m.message_id != ''
          AND m.id = (SELECT max(id) FROM messages m2 WHERE m2.message_id = m.message_id)
          AND (m.label = 'important' OR EXISTS (SELECT 1 FROM corrections c
               WHERE c.message_id = m.message_id AND c.topic = 'recruiting'))
          AND NOT EXISTS (SELECT 1 FROM job_mail j WHERE j.message_id = m.message_id)
          AND NOT EXISTS (SELECT 1 FROM application_emails a WHERE a.message_id = m.message_id)
        ORDER BY m.sent_at DESC, m.id DESC
        LIMIT ?
        """,
        (ACCOUNT, limit),
    ).fetchall()
    return [
        Pointer(r["folder"], r["uidvalidity"], r["uid"], r["message_id"], bool(r["marked"]))
        for r in rows
    ]


def read(mail: MailClient, pointers: Sequence[Pointer]) -> list[JobMail]:
    """The emails `pointers` name, read-only; ones that moved or vanished are left out."""
    by_folder: dict[str, list[Pointer]] = defaultdict(list)
    for pointer in pointers:
        by_folder[pointer.folder].append(pointer)
    found: list[JobMail] = []
    for folder, wanted in by_folder.items():
        uidvalidity = mail.open(folder)
        here = {p.uid: p for p in wanted if p.uidvalidity == uidvalidity}
        if not here:
            continue
        for item in mail.fetch(sorted(here)):
            seen = here.get(item.uid)
            if seen is None:
                continue
            message = parse_message(item.raw)
            if seen.message_id and message.message_id != seen.message_id:
                continue  # not the email the ledger saw under this UID
            found.append(job_mail(seen.ref, message, owner_marked=seen.owner_marked))
    return found
