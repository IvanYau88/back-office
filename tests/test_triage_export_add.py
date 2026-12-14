import csv
import json
from pathlib import Path

import pytest

from hugo.brain.store import Brain
from hugo.evals.dataset import load_eval_set
from hugo.mail.imap import MailClient
from hugo.triage.export import ExportError, export_for_labelling
from hugo.triage.export_add import AddResult, Quotas, add_to_export
from tests.mail_fakes import USER, FakeImap, raw_email

FRIEND = "friend@people.example"
LIST = {"List-Unsubscribe": "<https://letters.example/u>"}


def mailbox() -> FakeImap:
    """Three old inbox emails, three recent ones, an Archive, and one sent email."""
    imap = FakeImap()

    def add(
        folder: str, sender: str, subject: str, mid: str, h: dict[str, str] | None = None
    ) -> None:
        raw = raw_email(sender=sender, subject=subject, message_id=mid, headers=h)
        imap.add(folder, raw, sender=sender.rsplit("<", 1)[-1].rstrip(">"))

    add("INBOX", "Ana <ana@new.example>", "Hello from Ana", "<ana@new.example>")  # 101
    add("INBOX", "Letters <news@letters.example>", "Weekly news", "<n1@letters>", h=LIST)
    add("INBOX", f"Friend <{FRIEND}>", "Dinner?", "<f1@people.example>")  # 103
    for index in range(3):  # 104 to 106, the first export
        add("INBOX", "Power <billing@power.example>", f"Bill {index}", f"<b{index}@power>")
    add("Archive", "Power <billing@power.example>", "Bill 1 again", "<b1@power>")  # a copy
    add("Archive", f"Friend <{FRIEND}>", "Photos", "<f2@people.example>")  # 102
    add("Archive", "Shop <deals@shop.example>", "Sale", "<s1@shop>", h=LIST)  # 103
    imap.add(
        "Sent",
        raw_email(sender=f"Owner <{USER}>", subject="Re: Dinner?", to=f"Friend <{FRIEND}>"),
        sender=USER,
        to=FRIEND,
    )
    return imap


def first_export(tmp_path: Path, imap: FakeImap) -> Path:
    """The first export, labelled by the owner, in the shape written before `source` existed."""
    brain = Brain.open(tmp_path / "state.db")
    out = tmp_path / "eval"
    export_for_labelling(
        brain,
        MailClient(imap, live=False),
        out,
        inbox_count=3,
        spam_count=0,
        history_days=7,
        force=False,
    )
    brain.close()
    csv_path = out / "emails.csv"
    with csv_path.open(newline="") as stream:
        rows = list(csv.reader(stream))
    with csv_path.open("w", newline="") as stream:
        labels = ["", "receipts_bills", "promo", "receipts_bills"]
        csv.writer(stream).writerows(
            [[*row[:6], labels[n] if n else "label"] for n, row in enumerate(rows)]
        )
    inputs = out / "emails.jsonl"
    old = [json.loads(line) for line in inputs.read_text().splitlines()]
    for record in old:
        del record["message_id"], record["source"]
    inputs.write_text("".join(json.dumps(r) + "\n" for r in old))
    for path in (csv_path, inputs):
        path.chmod(0o600)
    return out


def add(tmp_path: Path, imap: FakeImap, **quotas: int) -> AddResult:
    brain = Brain.open(tmp_path / "state.db")
    try:
        return add_to_export(
            brain,
            MailClient(imap, live=False),
            tmp_path / "eval",
            quotas=Quotas(**({"scan": 50} | quotas)),
            history_days=7,
        )
    finally:
        brain.close()


def read_rows(out: Path) -> list[dict[str, str]]:
    with (out / "emails.csv").open(newline="") as stream:
        return list(csv.DictReader(stream))


def test_add_appends_new_rows_and_leaves_every_old_row_and_label_alone(tmp_path: Path) -> None:
    imap = mailbox()
    out = first_export(tmp_path, imap)
    before_rows = read_rows(out)
    before_inputs = (out / "emails.jsonl").read_bytes()

    result = add(tmp_path, imap)

    rows = read_rows(out)
    assert rows[: len(before_rows)] == [row | {"source": "recent"} for row in before_rows]
    assert [r["label"] for r in rows[:3]] == ["receipts_bills", "promo", "receipts_bills"]
    assert (out / "emails.jsonl").read_bytes().startswith(before_inputs)
    new = rows[len(before_rows) :]
    assert all(r["label"] == "" for r in new)
    assert {(r["source"], r["subject"]) for r in new} == {
        ("sent_contact", "Dinner?"),
        ("sent_contact", "Photos"),
        ("first_contact", "Hello from Ana"),
        ("archive", "Sale"),
        ("older_inbox", "Weekly news"),
    }
    assert {r["subject"]: r["found_in"] for r in new}["Photos"] == "archive"
    assert result.added == {
        "sent_contact": 2,
        "first_contact": 1,
        "archive": 1,
        "older_inbox": 1,
    }
    inputs = [json.loads(line) for line in (out / "emails.jsonl").read_text().splitlines()]
    assert [i["id"] for i in inputs] == [r["id"] for r in rows]
    assert inputs[-1]["message_id"]
    assert inputs[-1]["source"] == new[-1]["source"]
    assert load_eval_set(out).skipped == len(new)
    assert imap.changes() == []


def test_add_skips_mail_already_in_the_set_by_id_and_by_message_id(tmp_path: Path) -> None:
    imap = mailbox()
    out = first_export(tmp_path, imap)
    result = add(tmp_path, imap)
    subjects = [r["subject"] for r in read_rows(out)]
    # The Archive copy of a set email has another id but the same Message-ID.
    assert "Bill 1 again" not in subjects
    assert result.skipped_known == 1

    rows = read_rows(out)
    again = add(tmp_path, imap)
    assert sum(again.added.values()) == 0
    assert read_rows(out) == rows
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids))


def test_add_backs_up_both_files_first_and_keeps_everything_owner_only(tmp_path: Path) -> None:
    imap = mailbox()
    out = first_export(tmp_path, imap)
    before = {name: (out / name).read_bytes() for name in ("emails.csv", "emails.jsonl")}
    result = add(tmp_path, imap)
    assert result.backups is not None
    csv_backup, inputs_backup = result.backups
    assert csv_backup.read_bytes() == before["emails.csv"]
    assert inputs_backup.read_bytes() == before["emails.jsonl"]
    for path in (out / "emails.csv", out / "emails.jsonl", csv_backup, inputs_backup):
        assert path.stat().st_mode & 0o777 == 0o600
    assert not list(out.glob(".*.tmp"))


def test_add_says_when_a_source_has_fewer_emails_than_asked(tmp_path: Path) -> None:
    imap = mailbox()
    first_export(tmp_path, imap)
    result = add(tmp_path, imap, archive=4)
    assert result.added["archive"] == 1
    assert "archive: found 1 of 4" in result.notes


def test_add_needs_an_export_and_a_read_only_client(tmp_path: Path) -> None:
    with pytest.raises(ExportError, match="no export"):
        add(tmp_path, mailbox())
    out = first_export(tmp_path, mailbox())
    with pytest.raises(ExportError, match="only reads"):
        add_to_export(
            Brain.open(tmp_path / "state.db"),
            MailClient(FakeImap(live=True), live=True),
            out,
            quotas=Quotas(),
            history_days=7,
        )


def test_add_says_when_a_sender_history_could_not_be_read(tmp_path: Path) -> None:
    imap = mailbox()
    first_export(tmp_path, imap)
    imap.fail_searches = True
    result = add(tmp_path, imap)
    assert result.added["first_contact"] == 0  # an unknown history is never a first contact
    assert any("could not be read" in note for note in result.notes)


def test_add_keeps_a_topic_column_the_owner_added(tmp_path: Path) -> None:
    imap = mailbox()
    out = first_export(tmp_path, imap)
    add(tmp_path, imap, sent_contact=1, first_contact=0, archive=0, older_inbox=0)
    path = out / "emails.csv"
    with path.open(newline="") as stream:
        rows = list(csv.reader(stream))
    rows[0].append("topic")
    for row in rows[1:]:
        row.append("work" if row[6] == "important" else "")
    rows[1][6], rows[1][-1] = "important", "work"
    with path.open("w", newline="") as stream:
        csv.writer(stream).writerows(rows)
    before = read_rows(out)

    result = add(tmp_path, imap)

    after = read_rows(out)
    assert sum(result.added.values()) > 0
    assert after[: len(before)] == before
    assert list(after[0]) == [*rows[0]]
    assert all(r["topic"] == "" for r in after[len(before) :])
    assert after[0]["topic"] == "work"
    assert load_eval_set(out).emails
