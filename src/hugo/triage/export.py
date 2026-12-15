"""`hugo mail export`: recent emails for the owner to label, and what the model will see for each.

It writes two files in `data/eval/`, both readable by their owner only:

- `emails.csv`, for labelling: id, where it was found, date, sender, subject, a short snippet,
  and an empty `label` column. Fill it with one of the triage labels, or leave it blank to
  skip that email.
- `emails.jsonl`, one line per email with the exact input the model gets, sender facts
  included, and the signals code decides with. The eval reads it, so a scored run never needs
  the mail server and gives the same input every time.

Reading is read-only: folders are opened with EXAMINE and messages fetched with BODY.PEEK.
An existing export is never overwritten unless asked, and then it is kept as a backup first,
because it may hold the owner's labels.
"""

import csv
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TextIO

from hugo.brain.mailstate import SenderHistory
from hugo.brain.store import Actor, Brain, LogKind
from hugo.mail.imap import MailClient
from hugo.mail.message import MailMessage, parse_message
from hugo.triage.pipeline import sender_histories
from hugo.triage.signals import LABELS, model_input, signals_for, signals_record

CSV_NAME = "emails.csv"
INPUTS_NAME = "emails.jsonl"
CSV_SNIPPET_CHARS = 300
CSV_COLUMNS = ("id", "found_in", "date", "from", "subject", "snippet", "label", "source")
# How a row was picked. `hugo mail export` takes the newest mail; `--add` takes the others.
RECENT = "recent"
SENT_CONTACT = "sent_contact"  # from someone the owner has written to
FIRST_CONTACT = "first_contact"  # a first email from a new sender, not sent to a list
ARCHIVE = "archive"  # from the Archive folder
OLDER_INBOX = "older_inbox"  # inbox mail from before the first export


Row = tuple[str, bool, int, int, MailMessage]  # folder, in spam, UIDVALIDITY, UID, message


class ExportError(Exception):
    """The export would overwrite labels, or the mail could not be read."""


@dataclass(frozen=True)
class ExportResult:
    csv_path: Path
    inputs_path: Path
    inbox: int
    spam: int
    backup: Path | None


def export_for_labelling(
    brain: Brain,
    mail: MailClient,
    out_dir: Path,
    *,
    inbox_count: int,
    spam_count: int,
    history_days: int,
    force: bool,
) -> ExportResult:
    if mail.live:
        raise ExportError("an export only reads: open the mail client for a dry run")
    csv_path = out_dir / CSV_NAME
    inputs_path = out_dir / INPUTS_NAME
    if csv_path.exists() and not force:
        raise ExportError(
            f"{csv_path} already exists and may hold your labels: use --force to replace it "
            "(the old file is kept as a backup)"
        )
    with brain.run("mail-export", dry_run=True) as run:
        boxes = mail.mailboxes()
        batches = [(boxes.inbox.name, inbox_count, False)]
        if boxes.junk is not None and spam_count > 0:
            batches.append((boxes.junk.name, spam_count, True))
        rows: list[Row] = []
        for folder, count, in_spam in batches:
            uidvalidity = mail.open(folder)
            for item in mail.fetch(mail.recent_uids(count)):
                rows.append((folder, in_spam, uidvalidity, item.uid, parse_message(item.raw)))
        histories = sender_histories(
            brain, mail, boxes, [row[4] for row in rows], max_age=timedelta(days=history_days)
        )
        backup = backup_export(csv_path, inputs_path) if csv_path.exists() else None
        out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        inbox = write_rows(rows, histories, csv_path, inputs_path)
        brain.log(
            run,
            LogKind.OUTCOME,
            Actor.CODE,
            data={"exported_inbox": inbox, "exported_spam": len(rows) - inbox},
        )
    return ExportResult(csv_path, inputs_path, inbox, len(rows) - inbox, backup)


def write_rows(
    rows: Sequence[Row],
    histories: Mapping[str, SenderHistory],
    csv_path: Path,
    inputs_path: Path,
    *,
    columns: Sequence[str] = CSV_COLUMNS,
) -> int:
    """Write `rows` as a new export, with each sender's history, and return how many came from
    the inbox. `columns` may add trailing columns, which are left blank."""
    blank = [""] * (len(columns) - len(CSV_COLUMNS))
    with _private(csv_path) as table, _private(inputs_path) as inputs:
        writer = csv.writer(table)
        writer.writerow(columns)
        for folder, in_spam, uidvalidity, uid, message in rows:
            item_id = f"yahoo:{folder}:{uidvalidity}:{uid}"
            signals = signals_for(message, histories.get(message.sender_address), in_spam=in_spam)
            payload = model_input(message, signals)
            writer.writerow(
                [
                    item_id,
                    "spam" if in_spam else "inbox",
                    message.date,
                    payload["from"],
                    payload["subject"],
                    payload["snippet"][:CSV_SNIPPET_CHARS],
                    "",
                    RECENT,
                    *blank,
                ]
            )
            record = {
                "id": item_id,
                "in_spam": in_spam,
                "sender": message.sender_address,
                "signals": signals_record(signals),
                "input": payload,
                "source": RECENT,
                "message_id": message.message_id.strip(),
            }
            inputs.write(json.dumps(record, ensure_ascii=False) + "\n")
    return sum(1 for row in rows if not row[1])


def label_help() -> str:
    return "Labels: " + ", ".join(LABELS) + ". Leave a label blank to skip that email."


def backup_export(csv_path: Path, inputs_path: Path) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    backup = csv_path.with_name(f"{csv_path.name}.bak-{stamp}")
    os.replace(csv_path, backup)
    if inputs_path.exists():
        os.replace(inputs_path, inputs_path.with_name(f"{inputs_path.name}.bak-{stamp}"))
    return backup


def _private(path: Path) -> TextIO:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    return os.fdopen(descriptor, "w", encoding="utf-8", newline="")
