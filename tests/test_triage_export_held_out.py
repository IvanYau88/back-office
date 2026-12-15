import csv
import json
from pathlib import Path

import pytest

from hugo.brain.store import Brain
from hugo.mail.imap import MailClient
from hugo.triage.export import ExportError, ExportResult, export_for_labelling
from hugo.triage.export_add import Quotas, add_to_export
from hugo.triage.export_held_out import TooFewNewEmails, export_held_out
from tests.mail_fakes import FakeImap, raw_email


def add_mail(imap: FakeImap, folder: str, name: str, *, message_id: str = "") -> int:
    return imap.add(
        folder,
        raw_email(subject=name, message_id=message_id or f"<{name}@a.example>"),
        sender="billing@power.example",
    )


def with_dev_set(tmp_path: Path) -> tuple[FakeImap, Brain]:
    """A mailbox whose 3 inbox and 2 spam emails are the dev set."""
    imap = FakeImap()
    for index in range(3):
        add_mail(imap, "INBOX", f"dev-inbox-{index}")
    for index in range(2):
        add_mail(imap, "Bulk", f"dev-spam-{index}")
    brain = Brain.open(tmp_path / "state.db")
    export_for_labelling(
        brain,
        MailClient(imap, live=False),
        tmp_path / "eval",
        inbox_count=10,
        spam_count=10,
        history_days=7,
        force=False,
    )
    return imap, brain


def held_out(
    tmp_path: Path,
    imap: FakeImap,
    brain: Brain,
    *,
    minimum: int = 1,
    inbox: int = 80,
    spam: int = 20,
    force: bool = False,
) -> ExportResult:
    return export_held_out(
        brain,
        MailClient(imap, live=False),
        tmp_path / "eval",
        tmp_path / "eval" / "test",
        inbox_count=inbox,
        spam_count=spam,
        minimum=minimum,
        history_days=7,
        force=force,
    )


def subjects(csv_path: Path) -> list[str]:
    with csv_path.open(encoding="utf-8", newline="") as table:
        return [row["subject"] for row in csv.DictReader(table)]


def test_only_mail_that_arrived_after_the_dev_set_is_taken(tmp_path: Path) -> None:
    imap, brain = with_dev_set(tmp_path)
    for index in range(4):
        add_mail(imap, "INBOX", f"new-inbox-{index}")
    add_mail(imap, "Bulk", "new-spam-0")
    result = held_out(tmp_path, imap, brain, inbox=3)
    assert (result.inbox, result.spam) == (3, 1)
    assert result.csv_path == tmp_path / "eval" / "test" / "emails.csv"
    # The newest first, and nothing from the dev set.
    assert subjects(result.csv_path) == ["new-inbox-3", "new-inbox-2", "new-inbox-1", "new-spam-0"]
    with result.csv_path.open(encoding="utf-8", newline="") as table:
        header = next(csv.reader(table))
    assert header[-2:] == ["source", "topic"]
    records = [json.loads(line) for line in result.inputs_path.read_text().splitlines()]
    assert [r["input"]["subject"] for r in records] == subjects(result.csv_path)
    assert oct(result.csv_path.stat().st_mode & 0o777) == "0o600"
    # The dev set is untouched.
    assert len(subjects(tmp_path / "eval" / "emails.csv")) == 5


def test_a_dev_email_moved_to_a_new_uid_is_still_left_out(tmp_path: Path) -> None:
    imap, brain = with_dev_set(tmp_path)
    add_mail(imap, "INBOX", "moved", message_id="<dev-spam-0@a.example>")
    add_mail(imap, "INBOX", "new-inbox-0")
    result = held_out(tmp_path, imap, brain)
    assert subjects(result.csv_path) == ["new-inbox-0"]


def test_too_few_new_emails_writes_nothing_and_says_how_many(tmp_path: Path) -> None:
    imap, brain = with_dev_set(tmp_path)
    add_mail(imap, "INBOX", "new-inbox-0")
    add_mail(imap, "Bulk", "new-spam-0")
    with pytest.raises(TooFewNewEmails, match=r"only 2 new emails .*\(1 inbox, 1 spam\).* 60"):
        held_out(tmp_path, imap, brain, minimum=60)
    assert not (tmp_path / "eval" / "test").exists()


def test_a_changed_uidvalidity_cannot_tell_new_mail_and_is_refused(tmp_path: Path) -> None:
    imap, brain = with_dev_set(tmp_path)
    imap.uidvalidity = 1818
    add_mail(imap, "INBOX", "new-inbox-0")
    with pytest.raises(ExportError, match="changed its UIDVALIDITY"):
        held_out(tmp_path, imap, brain)
    assert not (tmp_path / "eval" / "test").exists()


def test_without_a_dev_set_or_dev_spam_there_is_nothing_to_compare_with(tmp_path: Path) -> None:
    imap = FakeImap()
    brain = Brain.open(tmp_path / "state.db")
    with pytest.raises(ExportError, match="no dev set"):
        held_out(tmp_path, imap, brain)
    add_mail(imap, "INBOX", "dev-inbox-0")
    export_for_labelling(
        brain,
        MailClient(imap, live=False),
        tmp_path / "eval",
        inbox_count=10,
        spam_count=0,
        history_days=7,
        force=False,
    )
    with pytest.raises(ExportError, match="no email from Bulk"):
        held_out(tmp_path, imap, brain)


def test_an_existing_test_set_is_kept_unless_forced(tmp_path: Path) -> None:
    imap, brain = with_dev_set(tmp_path)
    add_mail(imap, "INBOX", "new-inbox-0")
    first = held_out(tmp_path, imap, brain)
    with pytest.raises(ExportError, match="may hold your labels"):
        held_out(tmp_path, imap, brain)
    add_mail(imap, "INBOX", "new-inbox-1")
    again = held_out(tmp_path, imap, brain, force=True)
    assert first.backup is None
    assert again.backup is not None
    assert again.backup.is_file()


def test_an_export_needs_a_read_only_client(tmp_path: Path) -> None:
    _, brain = with_dev_set(tmp_path)
    with pytest.raises(ExportError, match="only reads"):
        export_held_out(
            brain,
            MailClient(FakeImap(live=True), live=True),
            tmp_path / "eval",
            tmp_path / "eval" / "test",
            inbox_count=1,
            spam_count=1,
            minimum=0,
            history_days=7,
            force=False,
        )


def test_the_dev_set_never_takes_in_held_out_mail(tmp_path: Path) -> None:
    imap, brain = with_dev_set(tmp_path)
    add_mail(imap, "INBOX", "new-inbox-0")
    held = held_out(tmp_path, imap, brain)
    # The same email, copied to the Archive with a new UID, is still held out.
    add_mail(imap, "Archive", "copied", message_id="<new-inbox-0@a.example>")
    result = add_to_export(
        brain,
        MailClient(imap, live=False),
        tmp_path / "eval",
        quotas=Quotas(sent_contact=0, first_contact=0, archive=5, older_inbox=5, scan=50),
        history_days=7,
        held_out_dir=held.csv_path.parent,
    )
    assert sum(result.added.values()) == 0
    assert result.skipped_known >= 1
    assert "new-inbox-0" not in subjects(tmp_path / "eval" / "emails.csv")


def test_a_new_test_set_takes_only_mail_newer_than_both_sets(tmp_path: Path) -> None:
    imap, brain = with_dev_set(tmp_path)
    add_mail(imap, "INBOX", "test-inbox-0")
    add_mail(imap, "INBOX", "test-inbox-1")
    first = held_out(tmp_path, imap, brain)
    assert subjects(first.csv_path) == ["test-inbox-1", "test-inbox-0"]
    # A test email moved to a new UID, and a dev one, are left out like the rest of both sets.
    add_mail(imap, "INBOX", "moved-test", message_id="<test-inbox-0@a.example>")
    add_mail(imap, "INBOX", "moved-dev", message_id="<dev-inbox-1@a.example>")
    add_mail(imap, "INBOX", "new-inbox-0")
    add_mail(imap, "Bulk", "new-spam-0")
    again = held_out(tmp_path, imap, brain, force=True)
    assert subjects(again.csv_path) == ["new-inbox-0", "new-spam-0"]


def test_no_new_mail_since_the_test_set_writes_nothing(tmp_path: Path) -> None:
    imap, brain = with_dev_set(tmp_path)
    add_mail(imap, "INBOX", "test-inbox-0")
    first = held_out(tmp_path, imap, brain)
    before = first.csv_path.read_bytes()
    with pytest.raises(TooFewNewEmails, match=r"only 0 new emails since the dev and test sets"):
        held_out(tmp_path, imap, brain, force=True)
    assert first.csv_path.read_bytes() == before


def test_dev_and_test_sets_from_different_uidvalidity_are_refused(tmp_path: Path) -> None:
    imap, brain = with_dev_set(tmp_path)
    add_mail(imap, "INBOX", "test-inbox-0")
    first = held_out(tmp_path, imap, brain)
    for path in (first.csv_path, first.inputs_path):
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace(f":{imap.uidvalidity}:", ":1818:"), encoding="utf-8")
    add_mail(imap, "INBOX", "new-inbox-0")
    with pytest.raises(ExportError, match="different UIDVALIDITY values for INBOX"):
        held_out(tmp_path, imap, brain, force=True)
