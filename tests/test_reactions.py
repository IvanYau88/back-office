"""Stage 6d: the owner's reactions to the bot's nudges, and daily reminders.

Discord is faked at `http.client` (`tests/discord_fakes.py`); the worker runs the reaction
events exactly as in the service. Reactions can only acknowledge or snooze: tests here show
they never approve, move, or change mail.
"""

import ast
import http.client
import os
import sqlite3
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from hugo.brain.db import migrate
from hugo.brain.store import Brain
from hugo.config import AppConfig, NotifyChannel, NotifyConfig, RuntimeConfig
from hugo.notify.discord import DiscordBot
from hugo.notify.dispatch import dispatch
from hugo.notify.policy import ACK, SNOOZE
from hugo.notify.reactions import poll_reactions
from hugo.runtime import store
from hugo.runtime.attention import ReactionJob, snooze_time
from hugo.runtime.base import ACTION_WAITING, EMAIL_NEEDS_OWNER
from hugo.runtime.clock import iso
from hugo.runtime.store import EventKind, LeaseLostError
from hugo.runtime.worker import Worker
from tests.discord_fakes import BOT, CHANNEL, OWNER, STRANGER, FakeDiscord, token

CHICAGO = ZoneInfo("America/Chicago")
NOON = datetime(2026, 12, 15, 18, 0, tzinfo=UTC)  # 12:00 in Chicago
HOLDER = "w"


@dataclass
class Clock:
    now: datetime = NOON

    def __call__(self) -> datetime:
        return self.now


@dataclass
class Setup:
    brain: Brain
    config: AppConfig
    discord: FakeDiscord
    clock: Clock
    worker: Worker

    def at(self, now: datetime) -> None:
        self.clock.now = now
        store.heartbeat(self.brain.conn, holder=HOLDER, seconds=90, now=now)

    def later(self, **delta: float) -> None:
        self.at(self.clock.now + timedelta(**delta))

    def bot(self) -> DiscordBot:
        return DiscordBot(token(), channel=CHANNEL, owner=OWNER, timeout=5.0, sleep=lambda s: None)

    def send(self) -> Any:
        return dispatch(
            self.brain,
            self.config.notify,
            CHICAGO,
            sender=self.bot(),
            holder=HOLDER,
            now=self.clock.now,
        )

    def poll(self) -> list[int]:
        return poll_reactions(self.brain, self.bot(), holder=HOLDER, now=self.clock.now).events

    def work(self) -> None:
        while self.worker.run_once() is not None:
            pass

    def outbox(self, outbox_id: int) -> Any:
        return self.brain.conn.execute("SELECT * FROM outbox WHERE id = ?", (outbox_id,)).fetchone()

    def add(self, *reported: tuple[str, str]) -> int:
        with self.brain.run("yahoo-triage", dry_run=True) as run:
            return store.add_outbox(
                self.brain,
                run,
                "1 email needs you, check Hugo",
                reported=[(what, pointer, "") for what, pointer in reported],
                now=self.clock.now,
            )


_POINTER = iter(range(1, 10_000))


def email() -> tuple[str, str]:
    return (EMAIL_NEEDS_OWNER, f"yahoo:Inbox:7:{next(_POINTER)}")


@pytest.fixture
def setup(tmp_path: Path, config: AppConfig, monkeypatch: pytest.MonkeyPatch) -> Setup:
    fake = FakeDiscord()
    monkeypatch.setattr(http.client, "HTTPSConnection", fake.connection)
    config = replace(
        config,
        runtime=RuntimeConfig(time_zone="America/Chicago"),
        notify=NotifyConfig(channel=NotifyChannel.DISCORD, max_per_day=48),
    )
    brain = Brain.open(tmp_path / "state.db")
    clock = Clock()
    worker = Worker(
        brain,
        config,
        {EventKind.DISCORD_REACTION: ReactionJob(config)},
        clock=clock,
        holder=HOLDER,
        pid=os.getpid(),
    )
    worker.start()
    return Setup(brain, config, fake, clock, worker)


def sent_message(setup: Setup) -> str:
    assert setup.send().status == "sent"
    return setup.discord.last_message


# --- whose reactions count ----------------------------------------------------------------


def test_the_bots_own_reactions_and_strangers_are_ignored(setup: Setup) -> None:
    setup.add(email())
    message_id = sent_message(setup)
    reactions = setup.discord.messages[message_id]["reactions"]
    assert {u["id"] for users in reactions.values() for u in users} == {BOT}
    assert setup.poll() == []
    setup.discord.react(message_id, ACK, STRANGER)
    setup.discord.react(message_id, SNOOZE, STRANGER)
    assert setup.poll() == []
    assert setup.brain.conn.execute("SELECT count(*) FROM events").fetchone()[0] == 0


def test_the_owners_check_mark_acknowledges_and_stops_reminders(setup: Setup) -> None:
    item = setup.add(email())
    message_id = sent_message(setup)
    assert setup.outbox(item)["remind_at"] is not None
    setup.later(minutes=5)
    setup.discord.react(message_id, ACK)
    (event_id,) = setup.poll()
    assert setup.poll() == []  # seen once, one event
    setup.work()
    row = setup.outbox(item)
    assert (row["status"], row["remind_at"]) == ("shown", None)
    assert row["acked_at"] == iso(setup.clock.now)
    event = setup.brain.conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    assert (event["source"], event["kind"], event["status"]) == (
        "discord",
        "discord_reaction",
        "done",
    )
    logged = setup.brain.conn.execute(
        "SELECT actor, data FROM raw_log WHERE item_ref = ? AND data LIKE '%outbox_acked%'",
        (f"outbox:{item}",),
    ).fetchone()
    assert logged["actor"] == "owner"
    setup.later(days=2)
    assert setup.send().status == "nothing"


def test_the_alarm_clock_snoozes_to_the_set_time_tomorrow(setup: Setup) -> None:
    item = setup.add(email())
    message_id = sent_message(setup)
    setup.discord.react(message_id, SNOOZE)
    setup.poll()
    setup.work()
    tomorrow_nine = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)  # 09:00 in Chicago
    assert setup.outbox(item)["remind_at"] == iso(tomorrow_nine)
    setup.at(tomorrow_nine - timedelta(minutes=1))
    assert setup.send().status == "nothing"
    setup.at(tomorrow_nine)
    assert setup.send().status == "sent"
    assert setup.discord.contents == ["1 email needs you, check Hugo."] * 2


@pytest.mark.parametrize(
    ("first", "second", "acked"),
    [(ACK, SNOOZE, False), (SNOOZE, ACK, True)],
)
def test_the_latest_reaction_wins(setup: Setup, first: str, second: str, acked: bool) -> None:
    item = setup.add(email())
    message_id = sent_message(setup)
    setup.discord.react(message_id, first)
    setup.poll()
    setup.work()
    setup.later(minutes=3)
    setup.discord.react(message_id, second)
    setup.poll()
    setup.work()
    row = setup.outbox(item)
    assert (row["acked_at"] is not None) is acked
    assert (row["remind_at"] is None) is acked


def test_both_new_in_one_poll_snooze_wins(setup: Setup) -> None:
    item = setup.add(email())
    message_id = sent_message(setup)
    setup.discord.react(message_id, SNOOZE)
    setup.discord.react(message_id, ACK)
    assert len(setup.poll()) == 2
    setup.work()
    row = setup.outbox(item)
    assert row["acked_at"] is None
    assert row["remind_at"] is not None


def test_removing_a_reaction_changes_nothing_and_adding_it_again_counts(setup: Setup) -> None:
    item = setup.add(email())
    message_id = sent_message(setup)
    setup.discord.react(message_id, ACK)
    setup.poll()
    setup.work()
    setup.discord.unreact(message_id, ACK)
    assert setup.poll() == []
    assert setup.outbox(item)["acked_at"] is not None
    setup.discord.react(message_id, SNOOZE)
    setup.poll()
    setup.work()
    setup.discord.react(message_id, ACK)
    assert len(setup.poll()) == 1  # a second appearance is a new event
    setup.work()
    assert setup.outbox(item)["acked_at"] is not None


def test_a_rate_limited_poll_stops_and_tries_next_time(setup: Setup) -> None:
    setup.add(email())
    message_id = sent_message(setup)
    setup.discord.react(message_id, ACK)
    setup.discord.get_status = 429
    report = poll_reactions(setup.brain, setup.bot(), holder=HOLDER, now=setup.clock.now)
    assert (report.events, report.error) == ([], "http 429")
    setup.discord.get_status = 200
    assert len(setup.poll()) == 1


def messages_with_acks(setup: Setup, count: int) -> list[str]:
    """`count` nudges, oldest first, each with the owner's check mark under it."""
    sent = []
    for _ in range(count):
        setup.add(email())
        sent.append(sent_message(setup))
        setup.discord.react(sent[-1], ACK)
        setup.later(hours=2)
    return sent


def waiting_bot(setup: Setup, slept: list[float]) -> DiscordBot:
    def sleep(seconds: float) -> None:
        slept.append(seconds)
        setup.discord.seconds += seconds

    return DiscordBot(token(), channel=CHANNEL, owner=OWNER, timeout=5.0, sleep=sleep)


def test_a_poll_waits_out_discords_retry_after_and_reads_every_message(setup: Setup) -> None:
    """Before: every poll hit 429 after 2 messages and never read the later ones."""
    sent = messages_with_acks(setup, 5)
    setup.discord.get_bucket = 4  # four reaction lists a second, as Discord answered
    slept: list[float] = []
    report = poll_reactions(
        setup.brain, waiting_bot(setup, slept), holder=HOLDER, now=setup.clock.now
    )
    assert report.checked == 5
    assert report.error is None
    assert len(report.events) == 5
    assert slept == [1.0, 1.0]  # Discord's own retry_after, twice, each well under the cap
    listed = [r["path"] for r in setup.discord.requests if r["method"] == "GET"]
    assert sent[-1] in listed[0]  # the newest message is read first
    assert sent[0] in listed[-1]


def test_a_long_retry_after_ends_the_poll_with_the_newest_messages_read(setup: Setup) -> None:
    sent = messages_with_acks(setup, 5)
    setup.discord.get_bucket = 4
    setup.discord.get_window = 30.0  # longer than the bot waits inside a poll
    slept: list[float] = []
    report = poll_reactions(
        setup.brain, waiting_bot(setup, slept), holder=HOLDER, now=setup.clock.now
    )
    assert slept == []
    assert report.error == "http 429"
    assert report.checked == 2
    noted = {
        row["send_id"] for row in setup.brain.conn.execute("SELECT send_id FROM discord_reactions")
    }
    sends = {
        row["discord_message"]: row["id"]
        for row in setup.brain.conn.execute("SELECT id, discord_message FROM notify_sends")
    }
    assert noted == {sends[sent[-1]], sends[sent[-2]]}
    setup.discord.seconds += 30.0  # the next poll, once Discord's window has passed
    setup.discord.get_window = 1.0  # and Discord asks for a short wait again
    assert (
        len(
            poll_reactions(
                setup.brain, waiting_bot(setup, slept), holder=HOLDER, now=setup.clock.now
            ).events
        )
        == 3
    )


def test_only_the_lease_holder_polls(setup: Setup) -> None:
    with pytest.raises(LeaseLostError):
        poll_reactions(setup.brain, setup.bot(), holder="other", now=setup.clock.now)
    assert setup.discord.requests == []


# --- reminders ----------------------------------------------------------------------------


def test_no_reaction_means_one_reminder_a_day(setup: Setup) -> None:
    item = setup.add(email())
    sent_message(setup)
    setup.later(hours=23)
    assert setup.send().status == "nothing"
    setup.later(hours=1)
    assert setup.send().status == "sent"
    reminder = setup.brain.conn.execute(
        "SELECT kind FROM notify_sends ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert reminder["kind"] == "reminder"
    setup.later(hours=1)
    assert setup.send().status == "nothing"
    assert setup.discord.contents == ["1 email needs you, check Hugo."] * 2
    reminded = setup.discord.last_message  # the reminder has its own reactions to tap
    assert set(setup.discord.messages[reminded]["reactions"]) == {ACK, SNOOZE}
    setup.discord.react(reminded, ACK)
    setup.poll()
    setup.work()
    assert setup.outbox(item)["acked_at"] is not None
    setup.later(days=1)
    assert setup.send().status == "nothing"


def test_reminders_stop_after_a_week(setup: Setup) -> None:
    setup.add(email())
    sent_message(setup)
    for _ in range(6):
        setup.later(days=1)
        assert setup.send().status == "sent"
    setup.later(days=1)
    assert setup.send().status == "nothing"


def test_a_reminder_counts_only_what_still_needs_the_owner(setup: Setup) -> None:
    with setup.brain.run("yahoo-triage", dry_run=True) as run:
        run_id = run.id
    setup.brain.conn.execute(
        "INSERT INTO pending_actions (kind, account, folder, uidvalidity, uid, target, label, "
        "status, run_id, created_at, expires_at) VALUES ('move', 'yahoo', 'Inbox', 7, 1, "
        "'Hugo/Promo', 'promo', 'pending', ?, ?, ?)",
        (run_id, iso(NOON), iso(NOON + timedelta(days=7))),
    )
    setup.add((ACTION_WAITING, "action:1"), email())
    sent_message(setup)
    assert setup.discord.contents[-1] == "1 email needs you and 1 action waits for you, check Hugo."
    setup.brain.conn.execute("UPDATE pending_actions SET status = 'expired' WHERE id = 1")
    setup.later(days=1)
    assert setup.send().status == "sent"
    assert setup.discord.contents[-1] == "1 email needs you, check Hugo."


def test_hugo_outbox_acknowledges_too(setup: Setup) -> None:
    item = setup.add(email())
    sent_message(setup)
    with setup.brain.run("runtime", dry_run=True) as run:
        store.mark_shown(setup.brain, run, [item], now=setup.clock.now)
    setup.later(days=1)
    assert setup.send().status == "nothing"


# --- snooze timing across time zones ------------------------------------------------------


@pytest.mark.parametrize(
    ("zone", "seen", "expected"),
    [
        # late evening in Chicago: 09:00 the next calendar day, CST
        ("America/Chicago", datetime(2026, 12, 16, 5, 30, tzinfo=UTC), "2026-12-16T15:00:00Z"),
        # the same instant is already the 16th in Tokyo: 09:00 on the 17th, JST
        ("Asia/Tokyo", datetime(2026, 12, 16, 5, 30, tzinfo=UTC), "2026-12-17T00:00:00Z"),
        # the night clocks fall back (Nov 1, 2026): CDT today, CST tomorrow
        ("America/Chicago", datetime(2026, 10, 31, 17, 0, tzinfo=UTC), "2026-11-01T15:00:00Z"),
        # the night clocks spring forward (Mar 8, 2026): CST today, CDT tomorrow
        ("America/Chicago", datetime(2026, 3, 7, 17, 0, tzinfo=UTC), "2026-03-08T14:00:00Z"),
        # London's change (Mar 29, 2026): GMT today, BST tomorrow
        ("Europe/London", datetime(2026, 3, 28, 12, 0, tzinfo=UTC), "2026-03-29T08:00:00Z"),
    ],
)
def test_snooze_time_is_tomorrow_in_the_owners_zone(
    zone: str, seen: datetime, expected: str
) -> None:
    assert iso(snooze_time(seen, ZoneInfo(zone), "09:00")) == expected


def test_snooze_uses_the_configured_time_and_zone(setup: Setup) -> None:
    tokyo = replace(
        setup.config,
        runtime=RuntimeConfig(time_zone="Asia/Tokyo"),
        notify=replace(setup.config.notify, snooze_until="07:45"),
    )
    setup.worker._jobs = {EventKind.DISCORD_REACTION: ReactionJob(tokyo)}
    item = setup.add(email())
    message_id = sent_message(setup)
    setup.discord.react(message_id, SNOOZE)
    setup.poll()
    setup.work()
    # NOON UTC on Dec 15 is 03:00 on Dec 16 in Tokyo: 07:45 on Dec 17 there.
    assert setup.outbox(item)["remind_at"] == "2026-12-16T22:45:00Z"


# --- reactions never approve, move, or change mail ----------------------------------------


def test_reactions_never_approve_or_move(setup: Setup) -> None:
    with setup.brain.run("yahoo-triage", dry_run=True) as run:
        run_id = run.id
    setup.brain.conn.execute(
        "INSERT INTO pending_actions (kind, account, folder, uidvalidity, uid, target, label, "
        "status, run_id, created_at, expires_at) VALUES ('move', 'yahoo', 'Inbox', 7, 1, "
        "'Hugo/Promo', 'promo', 'pending', ?, ?, ?)",
        (run_id, iso(NOON), iso(NOON + timedelta(days=7))),
    )
    setup.add((ACTION_WAITING, "action:1"))
    message_id = sent_message(setup)
    for emoji in (ACK, SNOOZE, ACK):
        setup.discord.unreact(message_id, emoji)
        setup.discord.react(message_id, emoji)
        setup.poll()
        setup.work()
        setup.later(minutes=3)
    action = setup.brain.conn.execute("SELECT * FROM pending_actions").fetchone()
    assert (action["status"], action["decided_by"], action["event_id"]) == ("pending", None, None)
    kinds = {r[0] for r in setup.brain.conn.execute("SELECT kind FROM events")}
    assert kinds == {"discord_reaction"}
    assert setup.brain.conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 0


def test_the_reaction_code_cannot_reach_approvals_mail_or_the_model() -> None:
    source = Path(__file__).resolve().parents[1] / "src" / "hugo"
    for name in ("runtime/attention.py", "notify/reactions.py"):
        tree = ast.parse((source / name).read_text(encoding="utf-8"))
        imported = {
            node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
        } | {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        for forbidden in ("hugo.runtime.actions", "hugo.mail", "hugo.model", "hugo.triage"):
            assert not any(m.startswith(forbidden) for m in imported), (name, forbidden)


def test_migration_10_keeps_every_row_and_lets_an_entry_be_sent_again(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    migrate(conn, target=9)
    conn.executescript(
        """
        INSERT INTO runs VALUES ('r1', 'runtime', 1, 'a', 'b', 'done');
        INSERT INTO events (id, source, source_id, kind, payload, status, created_at,
            not_before, updated_at) VALUES (9, 'owner', 'action:1', 'action_approved', '{}',
            'pending', 'a', 'a', 'a');
        INSERT INTO outbox VALUES (3, 'r1', '1 email needs you, check Hugo', 'pending', 'a',
            NULL);
        INSERT INTO notify_sends (id, channel, status, emails, jobs, not_before, created_at,
            updated_at, sent_at) VALUES (4, 'discord', 'sent', 1, 0, 'a', 'a', 'a', 'a');
        INSERT INTO notify_items VALUES (3, 4);
        """
    )
    assert migrate(conn, target=10) == 10
    assert tuple(conn.execute("SELECT id, kind FROM events").fetchone()) == (9, "action_approved")
    send = conn.execute("SELECT kind, discord_message, reactions_added FROM notify_sends")
    assert tuple(send.fetchone()) == ("nudge", None, 0)
    outbox = conn.execute("SELECT acked_at, remind_at FROM outbox").fetchone()
    assert tuple(outbox) == (None, None)  # old webhook nudges are never reminded
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert dict(conn.execute("SELECT name, seq FROM sqlite_sequence").fetchall())["events"] == 9
    conn.execute(
        "INSERT INTO notify_sends (id, channel, status, kind, emails, jobs, not_before, "
        "created_at, updated_at) VALUES (5, 'discord', 'retry', 'reminder', 1, 0, 'a', 'a', 'a')"
    )
    conn.execute("INSERT INTO notify_items VALUES (3, 5)")  # one entry, a second send
    conn.execute(
        "INSERT INTO events (source, source_id, kind, payload, status, created_at, not_before, "
        "updated_at) VALUES ('discord', 'send:4:ack:1', 'discord_reaction', '{}', 'pending', "
        "'a', 'a', 'a')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO discord_reactions VALUES (4, 'thumbs_up', 1, 1, 'a', 'a')")


def test_the_bots_own_reactions_are_retried_a_few_times_only(setup: Setup) -> None:
    setup.add(email())
    real_answer = setup.discord.answer

    def no_reactions(method: str, path: str, body: bytes | None) -> tuple[int, bytes]:
        return (403, b"") if method == "PUT" else real_answer(method, path, body)

    setup.discord.answer = no_reactions  # type: ignore[method-assign]
    sent_message(setup)
    for _ in range(6):
        setup.poll()
    failed = setup.brain.conn.execute(
        "SELECT count(*) FROM raw_log WHERE data LIKE '%reactions_failed%'"
    ).fetchone()[0]
    assert failed == 3
    puts = [r for r in setup.discord.requests if r["method"] == "PUT"]
    assert len(puts) == 3  # each try stops at the first refused reaction
