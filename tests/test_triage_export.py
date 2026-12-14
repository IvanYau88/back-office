import csv
import json
from pathlib import Path

import pytest

from hugo.brain.store import Brain
from hugo.mail.imap import MailClient
from hugo.triage.export import ExportError, export_for_labelling, label_help
from hugo.triage.signals import LABELS, signals_from_record
from tests.mail_fakes import FakeImap, raw_email


def mailbox() -> FakeImap:
    imap = FakeImap()
    for index in range(5):
        imap.add(
            "INBOX",
            raw_email(
                subject=f"Inbox {index}", body="x " * 400, message_id=f"<i{index}@a.example>"
            ),
            sender="billing@power.example",
        )
    imap.add(
        "Bulk",
        raw_email(sender="Win <prize@lotto.example>", subject="You won"),
        sender="prize@lotto.example",
    )
    return imap


def export(tmp_path: Path, imap: FakeImap, *, force: bool = False, inbox: int = 3) -> Path:
    brain = Brain.open(tmp_path / "state.db")
    result = export_for_labelling(
        brain,
        MailClient(imap, live=False),
        tmp_path / "eval",
        inbox_count=inbox,
        spam_count=5,
        history_days=7,
        force=force,
    )
    assert (result.inbox, result.spam) == (inbox, 1)
    return result.csv_path


def test_the_export_has_an_empty_label_column_and_matching_model_inputs(tmp_path: Path) -> None:
    imap = mailbox()
    path = export(tmp_path, imap)
    with path.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [r["subject"] for r in rows] == ["Inbox 4", "Inbox 3", "Inbox 2", "You won"]
    assert [r["found_in"] for r in rows] == ["inbox", "inbox", "inbox", "spam"]
    assert all(r["label"] == "" for r in rows)
    assert rows[0]["id"] == "yahoo:INBOX:1717:105"
    assert len(rows[0]["snippet"]) <= 300
    inputs = [
        json.loads(line) for line in (tmp_path / "eval" / "emails.jsonl").read_text().splitlines()
    ]
    assert [i["id"] for i in inputs] == [r["id"] for r in rows]
    assert inputs[3]["input"]["found_in"] == "the spam folder"
    assert set(inputs[0]["input"]["facts"]) >= {
        "owner_has_written_to_sender",
        "has_unsubscribe_link",
    }
    spam_signals = signals_from_record(inputs[3]["signals"])
    assert spam_signals.in_spam_folder
    assert spam_signals.received_before == inputs[3]["input"]["facts"]["earlier_emails_from_sender"]
    for name in ("emails.csv", "emails.jsonl"):
        assert (tmp_path / "eval" / name).stat().st_mode & 0o777 == 0o600
    assert imap.changes() == []


def test_an_existing_export_is_never_overwritten_by_accident(tmp_path: Path) -> None:
    path = export(tmp_path, mailbox())
    path.write_text(path.read_text().replace(",,recent\n", ",promo,recent\n", 1))
    with pytest.raises(ExportError, match="may hold your labels"):
        export(tmp_path, mailbox())
    assert ",promo" in path.read_text()


def test_force_keeps_the_old_export_as_a_backup(tmp_path: Path) -> None:
    path = export(tmp_path, mailbox())
    labelled = path.read_text().replace(",,recent\n", ",promo,recent\n", 1)
    path.write_text(labelled)
    export(tmp_path, mailbox(), force=True)
    backups = list((tmp_path / "eval").glob("emails.csv.bak-*"))
    assert len(backups) == 1
    assert backups[0].read_text() == labelled
    assert ",promo" not in path.read_text()


def test_an_export_needs_a_read_only_client(tmp_path: Path) -> None:
    with pytest.raises(ExportError, match="only reads"):
        export_for_labelling(
            Brain.open(tmp_path / "state.db"),
            MailClient(FakeImap(live=True), live=True),
            tmp_path / "eval",
            inbox_count=1,
            spam_count=0,
            history_days=7,
            force=False,
        )


def test_the_label_help_lists_every_label_including_notification_and_social() -> None:
    assert {"notification", "social"} <= set(LABELS)
    assert all(label in label_help() for label in LABELS)
