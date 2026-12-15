"""Corrections the owner made by moving mail, found read-only by comparing the ledger with the
mailbox.

For each email the ledger knows, Hugo checks whether it is still where the ledger left it: the
folder it moved it to, or the folder it found it in. An email is matched by UID under the same
UIDVALIDITY, and, once it has left, found again only by its Message-ID. Anything code cannot
be sure of is skipped, never guessed: a folder whose UIDVALIDITY changed, an email with no
Message-ID, one found nowhere (deleted, or in a folder not searched), or one found in more than
one place.

What counts as a correction:

| From                | To                | The correction                          |
|---------------------|-------------------|-----------------------------------------|
| the spam folder     | the inbox         | not spam, unless Hugo planned a rescue  |
| anywhere but spam   | the spam folder   | spam, unless Hugo said spam             |
| a Hugo/ folder      | the inbox         | not the label that sent it there        |
| a Hugo/ folder      | another Hugo/ one | that folder's label                     |

Moves into Archive, or anywhere else, say nothing about a label and are not corrections.
"""

from collections import defaultdict
from dataclasses import dataclass, field

from hugo.brain.mailstate import MessageRecord, message_record
from hugo.brain.store import Brain, Run
from hugo.learn.corrections import Correction, CorrectionError, record_correction
from hugo.learn.lessons import update_candidates
from hugo.mail.imap import MailClient, MailError
from hugo.mail.policy import is_hugo_folder

# Hugo/ folders and the label that sends mail there, from `triage.pipeline`.
FOLDER_LABELS = {
    "Hugo/Receipts": "receipts_bills",
    "Hugo/Newsletters": "newsletter",
    "Hugo/Notifications": "notification",
    "Hugo/Social": "social",
    "Hugo/Promo": "promo",
    "Hugo/Cold": "cold_outreach",
    "Hugo/Review": "spam",
}


@dataclass
class ScanReport:
    checked: int = 0
    still_there: int = 0
    moved: int = 0
    recorded: list[Correction] = field(default_factory=list)
    not_corrections: int = 0  # moves that say nothing against Hugo's label
    already_recorded: int = 0
    skipped: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    lessons: list[int] = field(default_factory=list)

    def summary(self) -> str:
        skipped = ", ".join(f"{count} {why}" for why, count in sorted(self.skipped.items()))
        return (
            f"checked {self.checked} emails: {self.still_there} where Hugo left them, "
            f"{self.moved} moved, {len(self.recorded)} new correction(s), "
            f"{self.already_recorded} already recorded, {self.not_corrections} moves that "
            f"correct nothing; skipped {skipped or 'none'}"
        )


def scan_corrections(brain: Brain, run: Run, mail: MailClient) -> ScanReport:
    """Find the owner's moves since Hugo decided, and record those that are corrections."""
    report = ScanReport()
    rows = [
        message_record(row)
        for row in brain.conn.execute(
            "SELECT * FROM messages WHERE status = 'labelled' OR status = 'needs_owner' ORDER BY id"
        )
    ]
    if not rows:
        return report
    boxes = mail.mailboxes()
    inbox, junk = boxes.inbox.name, boxes.junk.name if boxes.junk is not None else None
    hugo_folders = [f.name for f in mail.folders() if is_hugo_folder(f.name) and f.name != "Hugo"]
    search_in = [name for name in [inbox, junk, *hugo_folders] if name is not None]
    report.checked = len(rows)
    # Mail Hugo moved has a new UID the ledger does not know: it is found by Message-ID.
    missing = [record for record in rows if record.moved_to is not None]
    by_folder: dict[tuple[str, int], list[MessageRecord]] = defaultdict(list)
    for record in rows:
        if record.moved_to is None:
            by_folder[(record.folder, record.uidvalidity)].append(record)
    for (folder, uidvalidity), records in by_folder.items():
        present = _uids_if_same(mail, folder, uidvalidity)
        if present is None:
            report.skipped["in a folder that would not open or changed UIDVALIDITY"] += len(records)
            continue
        for record in records:
            if record.uid in present:
                report.still_there += 1
            else:
                missing.append(record)
    _find_moves(brain, run, mail, missing, search_in, inbox=inbox, junk=junk, report=report)
    return report


def _uids_if_same(mail: MailClient, folder: str, uidvalidity: int) -> set[int] | None:
    """Every UID in `folder`, or None when it will not open or its UIDVALIDITY changed."""
    try:
        if mail.open(folder) != uidvalidity:
            return None
        return set(mail.recent_uids(None))
    except MailError:
        return None


def _find_moves(
    brain: Brain,
    run: Run,
    mail: MailClient,
    missing: list[MessageRecord],
    search_in: list[str],
    *,
    inbox: str,
    junk: str | None,
    report: ScanReport,
) -> None:
    ids = sorted({r.message_id for r in missing if r.message_id})
    without_id = sum(1 for r in missing if not r.message_id)
    if without_id:
        report.skipped["with no Message-ID to find them by"] += without_id
    where, unknown = _locate(mail, ids, search_in)
    for record in missing:
        if not record.message_id:
            continue
        if record.message_id in unknown:
            report.skipped["whose search failed"] += 1
            continue
        places = where.get(record.message_id, [])
        if not places:
            report.skipped["found nowhere (deleted or in a folder not searched)"] += 1
            continue
        if len(places) > 1:
            report.skipped["found in more than one folder"] += 1
            continue
        start = record.moved_to or record.folder
        if places[0] == start:
            report.still_there += 1
            continue
        report.moved += 1
        verdict = _verdict(record, start, places[0], inbox=inbox, junk=junk)
        if verdict is None:
            report.not_corrections += 1
            continue
        label, not_label = verdict
        try:
            correction = record_correction(
                brain,
                run,
                source="detected",
                triage_run_id=record.run_id,
                sender=record.sender,
                message_id=record.message_id,
                place=(record.folder, record.uidvalidity, record.uid),
                hugo_label=record.label,
                label=label,
                not_label=not_label,
            )
        except CorrectionError:
            report.already_recorded += 1
            continue
        report.recorded.append(correction)
        report.lessons += update_candidates(brain, run, record.sender)


def _locate(
    mail: MailClient, ids: list[str], search_in: list[str]
) -> tuple[dict[str, list[str]], set[str]]:
    """The folders each Message-ID is in now, and the ids whose search failed somewhere."""
    where: dict[str, list[str]] = defaultdict(list)
    unknown: set[str] = set()
    for folder in search_in:
        for message_id, uids in mail.find_message_ids(folder, ids).items():
            if uids is None:
                unknown.add(message_id)
            elif uids:
                where[message_id].append(folder)
    return where, unknown


def _verdict(
    record: MessageRecord, start: str, now: str, *, inbox: str, junk: str | None
) -> tuple[str | None, str | None] | None:
    """(label, not_label) for a move from `start` to `now`, or None if it corrects nothing."""
    hugo = record.label
    if junk is not None and now == junk:
        return None if hugo == "spam" else ("spam", None)
    if junk is not None and start == junk and now == inbox:
        # Not spam. Hugo agreed already when it planned to rescue the email.
        if record.planned_folder is not None:
            return None
        return (None, "spam")
    if start in FOLDER_LABELS and now == inbox:
        return (None, FOLDER_LABELS[start])
    if start in FOLDER_LABELS and now in FOLDER_LABELS and now != start:
        label = FOLDER_LABELS[now]
        return None if label == hugo else (label, None)
    return None
