"""The job-tracking eval: the exported set, label parsing, and grouping-based scoring."""

import csv
import json
from pathlib import Path

import pytest

from hugo.brain.mailstate import MessageRecord, record_message
from hugo.brain.store import Brain
from hugo.jobsearch import evals
from hugo.jobsearch.tracker import Tracked
from hugo.mail.imap import MailClient
from tests.mail_fakes import FakeImap, raw_email


def _write_set(tmp_path: Path, rows: list[dict[str, str]]) -> Path:
    eval_dir = tmp_path / "eval"
    folder = evals.set_dir(eval_dir)
    folder.mkdir(parents=True)
    with (folder / evals.CSV_NAME).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=evals.COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({c: row.get(c, "") for c in evals.COLUMNS})
    with (folder / evals.INPUTS_NAME).open("w", encoding="utf-8") as handle:
        for n, row in enumerate(rows):
            handle.write(
                json.dumps(
                    {
                        "ref": row["id"],
                        "message_id": f"<{n}@x.example>",
                        "in_reply_to": "",
                        "references": [],
                        "sender_address": "a@x.example",
                        "sender_name": "",
                        "subject": "s",
                        "snippet": "",
                        "sent_at": f"2026-12-0{n + 1}T00:00:00Z",
                        "owner_marked": False,
                    }
                )
                + "\n"
            )
    return eval_dir


def test_scoring_compares_groupings_not_ids(tmp_path: Path) -> None:
    eval_dir = _write_set(
        tmp_path,
        [
            {"id": "e1", "application": "Acme analyst", "stage": "applied", "company": "Acme"},
            {"id": "e2", "application": "acme analyst", "stage": "interviewing"},
            {"id": "e3", "application": "none"},
            {"id": "e4", "application": "Other", "stage": "no_change", "company": "Other"},
            {"id": "e5"},  # not labelled yet: left out
        ],
    )
    mails, labels = evals.load_set(eval_dir)
    assert [m.ref for m in mails] == ["e1", "e2", "e3", "e4"]
    brain = Brain.open(tmp_path / "s.db")
    results = [
        Tracked("e1", "<0@x.example>", "new", application_id=7, stage="no_change"),
        Tracked("e2", "<1@x.example>", "linked", application_id=7, stage="interviewing"),
        Tracked("e3", "<2@x.example>", "not_job_related"),
        Tracked("e4", "<3@x.example>", "linked", application_id=7, stage="no_change"),
    ]
    result, rows = evals.score(mails, labels, results, brain)
    # e2's owner name differs in case only, so it is a different application: wrong.
    assert [r["match_right"] for r in rows] == [True, False, True, False]
    assert (result.match_right, result.emails, result.job_emails) == (2, 4, 3)
    assert (result.stage_right, result.stage_asked) == (2, 3)  # e1 starts at applied


def test_a_bad_stage_label_is_refused(tmp_path: Path) -> None:
    eval_dir = _write_set(tmp_path, [{"id": "e1", "application": "A", "stage": "hired"}])
    with pytest.raises(evals.JobsEvalError, match="not a stage"):
        evals.load_set(eval_dir)


def test_export_takes_ledger_important_mail_and_dev_recruiting_rows(tmp_path: Path) -> None:
    imap = FakeImap()
    led = imap.add("INBOX", raw_email(message_id="<led@x.example>", body=" ".join(["w"] * 400)))
    dev = imap.add("INBOX", raw_email(message_id="<dev@x.example>"))
    imap.add("INBOX", raw_email(message_id="<promo@x.example>"))
    brain = Brain.open(tmp_path / "s.db")
    with brain.run("yahoo-triage", dry_run=True) as run:
        record_message(brain, run, _record(led, "<led@x.example>", "important"))
        record_message(brain, run, _record(led + 2, "<promo@x.example>", "promo"))
    dev_csv = tmp_path / "emails.csv"
    dev_csv.write_text(
        "id,label,topic\n"
        f"yahoo:INBOX:{imap.uidvalidity}:{dev},important,recruiting\n"
        f"yahoo:INBOX:{imap.uidvalidity}:{led + 2},promo,\n",
        encoding="utf-8",
    )
    eval_dir = tmp_path / "eval"
    count = evals.export(
        brain, MailClient(imap, live=False), eval_dir=eval_dir, dev_csv=dev_csv, force=False
    )
    assert count == 2
    with (eval_dir / "jobs" / "emails.csv").open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert {r["application"] for r in rows} == {""}
    assert all(len(r["snippet"]) <= evals.CSV_SNIPPET_CHARS for r in rows)
    assert (eval_dir / "jobs" / "emails.csv").stat().st_mode & 0o777 == 0o600
    assert imap.changes() == []
    with pytest.raises(evals.JobsEvalError, match="--force"):
        evals.export(
            brain, MailClient(imap, live=False), eval_dir=eval_dir, dev_csv=dev_csv, force=False
        )


def _record(uid: int, message_id: str, label: str) -> MessageRecord:
    return MessageRecord(
        folder="INBOX",
        uidvalidity=FakeImap().uidvalidity,
        uid=uid,
        message_id=message_id,
        in_reply_to="",
        sender="a@x.example",
        sent_at="2026-12-11T09:30:00+00:00",
        label=label,
        status="labelled",
        decided_by="model",
        planned_folder=None,
        moved_to=None,
    )
