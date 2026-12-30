"""One day's email on The Hub: the stored arrivals joined to the ledger, and its page."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from hugo.board.mailday import MailDay, mail_day
from hugo.brain.mailstate import MessageRecord, record_message
from hugo.brain.store import Brain
from hugo.config import AppConfig
from hugo.mail.imap import MailClient
from hugo.mail.received import ReceivedDay, load_day, read_day, save_day
from tests.mail_fakes import FakeImap, raw_email
from tests.test_board import Board, make_board

ZONE = ZoneInfo("America/Chicago")
DAY = date(2026, 12, 29)
NOW = datetime(2026, 12, 30, 7, tzinfo=UTC)


def deliver(fake: FakeImap, folder: str, name: str, received: str) -> int:
    uid = fake.add(
        folder,
        raw_email(
            sender=f"{name} <{name.lower()}@shop.example>",
            subject=f"About {name}",
            message_id=f"<{name}@shop.example>",
        ),
    )
    fake.folders[folder][-1].received = received
    return uid


@pytest.fixture
def brain(tmp_path: Path) -> Iterator[Brain]:
    opened = Brain.open(tmp_path / "state.db")
    yield opened
    opened.close()


@pytest.fixture
def box() -> FakeImap:
    fake = FakeImap()
    deliver(fake, "INBOX", "Before", "29-Dec-2026 05:59:59 +0000")  # 23:59:59 on the 28th
    deliver(fake, "INBOX", "First", "29-Dec-2026 06:00:00 +0000")
    deliver(fake, "INBOX", "Second", "29-Dec-2026 18:00:00 +0000")
    deliver(fake, "INBOX", "Third", "30-Dec-2026 05:59:59 +0000")
    deliver(fake, "INBOX", "After", "30-Dec-2026 06:00:00 +0000")
    deliver(fake, "Bulk", "Junky", "29-Dec-2026 20:00:00 +0000")
    return fake


def arrivals(fake: FakeImap) -> ReceivedDay:
    return read_day(MailClient(fake, live=False), DAY, ZONE, now=NOW)


def record(brain: Brain, name: str, **values: Any) -> None:
    base = MessageRecord(
        folder="INBOX",
        uidvalidity=1717,
        uid=0,
        message_id=f"<{name}@shop.example>",
        in_reply_to="",
        sender=f"{name.lower()}@shop.example",
        sent_at="2026-12-29T12:00:00+00:00",
        label=None,
        status="labelled",
        decided_by="model",
        planned_folder=None,
        moved_to=None,
        subject=f"About {name}",
    )
    with brain.run("yahoo-triage", dry_run=True) as run:
        record_message(brain, run, replace(base, **values))


def names(shown: MailDay) -> tuple[list[str], list[str], list[str]]:
    def of(mails: list[Any]) -> list[str]:
        return [m.subject.removeprefix("About ") for m in mails]

    return of(shown.important), of(shown.other), of(shown.unsorted)


def test_the_day_is_the_owners_and_reading_it_changes_nothing(
    box: FakeImap, tmp_path: Path
) -> None:
    received = arrivals(box)
    assert [m.subject for m in received.emails] == [
        "About Third",
        "About Second",
        "About First",
        "About Junky",
    ]
    assert [m.in_spam for m in received.emails] == [False, False, False, True]
    assert box.changes() == []
    path = save_day(tmp_path, DAY, received)
    assert path.stat().st_mode & 0o777 == 0o600
    assert load_day(tmp_path, DAY) == received
    assert load_day(tmp_path, date(2026, 12, 28)) is None


def test_a_single_digit_day_is_read(box: FakeImap) -> None:
    deliver(box, "INBOX", "NewYear", " 2-Jan-2027 12:00:00 -0600")
    found = read_day(MailClient(box, live=False), date(2027, 1, 2), ZONE, now=NOW)
    assert [m.subject for m in found.emails] == ["About NewYear"]


def test_every_arrival_is_in_one_group_and_none_is_left_out(brain: Brain, box: FakeImap) -> None:
    received = arrivals(box)
    uid = {m.subject.removeprefix("About "): m.uid for m in received.emails}
    record(brain, "First", uid=uid["First"], label="important")
    # Its sender dated it another day; the server's arrival time decides.
    record(brain, "Second", uid=uid["Second"], label="promo", sent_at="2026-12-20T12:00:00+00:00")
    record(brain, "Gone", uid=900, label="promo")  # sorted, then deleted by the owner
    record(brain, "Other", uid=901, label="promo", sent_at="2026-12-28T12:00:00+00:00")
    # The same email, since moved to a folder of its own: counted once.
    record(brain, "First", folder="Archive", uid=5, label="important")
    # Sorted, then moved within the mailbox: its new UID keeps the label Hugo gave it.
    record(brain, "Third", folder="Bulk", uid=6, label="newsletter")
    # Delivered twice, to the inbox and to spam: two emails arrived, and both show.
    deliver(box, "Bulk", "Second", "29-Dec-2026 18:00:00 +0000")
    received = arrivals(box)
    shown = mail_day(brain, DAY, ZONE, received)
    assert [sorted(group) for group in names(shown)] == [
        ["First"],
        ["Gone", "Second", "Third"],
        ["Junky", "Second"],
    ]
    assert len(shown.emails) == len(received.emails) + 1  # and the one that is gone


def test_an_undecided_email_is_not_sorted_and_the_owners_label_wins(
    brain: Brain, box: FakeImap
) -> None:
    received = arrivals(box)
    uid = {m.subject.removeprefix("About "): m.uid for m in received.emails}
    record(brain, "First", uid=uid["First"], status="needs_owner", decided_by="none")
    record(brain, "Second", uid=uid["Second"], label="promo")
    with brain.run("cli", dry_run=False) as run:
        log = brain.conn.execute("SELECT max(id) FROM raw_log").fetchone()[0]
        brain.conn.execute(
            "INSERT INTO corrections (at, run_id, triage_run_id, log_id, source, sender, folder, "
            "uidvalidity, uid, hugo_label, label) VALUES (?, ?, ?, ?, 'owner', 'x', 'INBOX', "
            "1717, ?, 'promo', 'important')",
            ("2026-12-30T06:00:00Z", run.id, run.id, log, uid["Second"]),
        )
    shown = mail_day(brain, DAY, ZONE, received)
    assert names(shown) == (["Second"], [], ["Third", "Junky", "First"])
    assert shown.unsorted[-1].undecided == "Hugo was unsure"


@pytest.fixture
def board(config: AppConfig, tmp_path: Path) -> Iterator[Board]:
    yield from make_board(config, tmp_path, allow_moves=False)


def test_the_page_escapes_mail_and_says_when_the_mailbox_was_not_read(
    board: Board, box: FakeImap
) -> None:
    board.sign_in()
    _, _, email = board.request("GET", "/email")
    assert email.count('href="/email?day=') == 2
    _, _, page = board.request("GET", "/email?day=2026-12-29")
    assert "Tuesday, December 29" in page
    assert "The mailbox was not checked for this day" in page
    deliver(box, "INBOX", "<script>x</script>", "29-Dec-2026 19:00:00 +0000")
    save_day(board.config.paths.data_dir, DAY, arrivals(box))
    _, _, page = board.request("GET", "/email?day=2026-12-29")
    assert "5 emails received: 0 important, 0 not important, 5 not sorted yet" in page
    assert "<script>x" not in page
    assert page.count("In the spam folder") == 1
    status, _, page = board.request("GET", "/email?day=nonsense")
    assert status == 200
    assert "<h1>Email</h1>" in page
