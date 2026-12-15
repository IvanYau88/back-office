"""Stage 6c: deferred approvals. Hugo proposes moves, only the owner approves, code re-checks.

Moves here only ever reach `FakeImap`, which runs the same allow-list as the real client.
"""

import io
import os
import sqlite3
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from hugo.brain.db import SCHEMA_VERSION, migrate
from hugo.brain.mailstate import messages
from hugo.brain.store import Brain
from hugo.cli import main
from hugo.config import AppConfig
from hugo.mail.imap import MailClient
from hugo.notify.policy import message
from hugo.runtime import store
from hugo.runtime.actions import (
    ActionJob,
    LiveMovesOffError,
    action,
    actions,
    approve,
    expire,
    propose_moves,
    reject,
)
from hugo.runtime.store import EventKind, EventStatus
from hugo.runtime.worker import Worker
from hugo.triage.pipeline import TriagePlan, triage_in_run
from tests.mail_fakes import FakeImap
from tests.test_cli import CONFIG
from tests.test_triage_pipeline import ANSWERS, World, make_world

NOW = datetime(2026, 12, 15, 18, 0, tzinfo=UTC)


class Killed(BaseException):
    """Stands in for kill -9 right after the server moved the email."""


@dataclass
class Clock:
    now: datetime = NOW

    def __call__(self) -> datetime:
        return self.now


@dataclass
class Setup:
    world: World
    config: AppConfig
    clock: Clock
    run_id: str

    @property
    def brain(self) -> Brain:
        return self.world.brain

    @property
    def imap(self) -> FakeImap:
        return self.world.imap

    def owner_run(self) -> Any:
        return self.brain.run("runtime", dry_run=False)

    def worker(self, holder: str, *, pid: int | None = None) -> Worker:
        job = ActionJob(
            self.config,
            open_mail=lambda live: MailClient(self.imap, live=live),
            clock=self.clock,
        )
        worker = Worker(
            self.brain,
            self.config,
            {EventKind.ACTION_APPROVED: job},
            clock=self.clock,
            holder=holder,
            pid=os.getpid() if pid is None else pid,
        )
        worker.start()
        return worker


def setup(tmp_path: Path, config: AppConfig, *, allow_moves: bool = True) -> Setup:
    """A dry-run triage of the fake mailbox, then its planned moves proposed."""
    world = make_world(tmp_path, ANSWERS, live=True)  # the fake server lets a live client in
    with world.brain.run("yahoo-triage", dry_run=True) as run:
        triage_in_run(
            world.brain,
            run,
            world.model,
            MailClient(world.imap, live=False),
            world.skill,
            plan=TriagePlan(inbox_limit=10, spam_limit=10, scan_corrections=False),
            history_days=7,
        )
        propose_moves(world.brain, run, [run.id], now=NOW)
    configured = replace(config, triage=replace(config.triage, allow_moves=allow_moves))
    return Setup(world, configured, Clock(), run.id)


def pending(s: Setup) -> list[int]:
    return [a.id for a in actions(s.brain)]


def moves(s: Setup) -> list[str]:
    return [c for c in s.imap.commands if c.startswith("UID MOVE")]


# --- proposing ----------------------------------------------------------------------------


def test_a_dry_run_proposes_its_planned_moves_and_moves_nothing(
    tmp_path: Path, config: AppConfig
) -> None:
    s = setup(tmp_path, config)
    planned = [m for m in messages(s.brain) if m.planned_folder]
    found = actions(s.brain)
    assert len(found) == len(planned) == 4
    assert all(a.target.startswith("Hugo/") and a.kind == "move" for a in found)
    assert moves(s) == []
    with s.brain.run("yahoo-triage", dry_run=True) as run:
        assert propose_moves(s.brain, run, [s.run_id], now=NOW) == []  # never twice


def test_a_new_plan_for_an_email_makes_the_old_action_stale(
    tmp_path: Path, config: AppConfig
) -> None:
    s = setup(tmp_path, config)
    first = actions(s.brain)[0]
    s.brain.conn.execute(
        "UPDATE messages SET planned_folder = 'Hugo/Review' WHERE uid = ? AND folder = ?",
        (first.uid, first.folder),
    )
    with s.brain.run("yahoo-triage", dry_run=True) as run:
        (new,) = propose_moves(s.brain, run, [s.run_id], now=NOW)
    assert action(s.brain, first.id).status == "stale"
    assert action(s.brain, new).target == "Hugo/Review"


def test_pending_actions_expire(tmp_path: Path, config: AppConfig) -> None:
    s = setup(tmp_path, config)
    with s.brain.run("runtime", dry_run=True) as run:
        assert expire(s.brain, run, now=NOW + timedelta(days=6)) == []
        assert len(expire(s.brain, run, now=NOW + timedelta(days=7))) == 4
    assert pending(s) == []


# --- what the schema refuses --------------------------------------------------------------


def test_the_schema_refuses_an_approval_not_by_the_owner(tmp_path: Path, config: AppConfig) -> None:
    s = setup(tmp_path, config)
    action_id = pending(s)[0]
    with pytest.raises(sqlite3.IntegrityError):
        s.brain.conn.execute(
            "UPDATE pending_actions SET status = 'approved', decided_by = 'code', "
            "decided_at = 'x' WHERE id = ?",
            (action_id,),
        )
    with pytest.raises(sqlite3.IntegrityError):
        s.brain.conn.execute(
            "UPDATE pending_actions SET status = 'approved', decided_at = 'x' WHERE id = ?",
            (action_id,),
        )


@pytest.mark.parametrize(
    ("kind", "target"),
    [("delete", "Hugo/Review"), ("move", "INBOX"), ("move", "Hugo"), ("move", "Hugo/a/b")],
)
def test_the_schema_refuses_anything_but_a_move_into_a_hugo_folder(
    tmp_path: Path, config: AppConfig, kind: str, target: str
) -> None:
    s = setup(tmp_path, config)
    with pytest.raises(sqlite3.IntegrityError):
        s.brain.conn.execute(
            "INSERT INTO pending_actions (kind, account, folder, uidvalidity, uid, target, "
            "label, status, run_id, created_at, expires_at) VALUES (?, 'yahoo', 'INBOX', 1, "
            "999, ?, 'spam', 'pending', ?, 'x', 'y')",
            (kind, target, s.run_id),
        )


# --- approving ----------------------------------------------------------------------------


def test_approving_needs_live_moves_on(tmp_path: Path, config: AppConfig) -> None:
    s = setup(tmp_path, config, allow_moves=False)
    with s.owner_run() as run, pytest.raises(LiveMovesOffError):
        approve(s.brain, run, pending(s), config=s.config, now=NOW)
    assert {a.status for a in actions(s.brain)} == {"pending"}
    assert store.events(s.brain) == []


def test_an_approval_is_one_event_per_action(tmp_path: Path, config: AppConfig) -> None:
    s = setup(tmp_path, config)
    ids = pending(s)[:2]
    with s.owner_run() as run:
        made = approve(s.brain, run, ids, config=s.config, now=NOW)
    assert len(made) == 2
    assert [e.source_id for e in store.events(s.brain)] == [f"action:{i}" for i in ids]
    with s.owner_run() as run, pytest.raises(Exception, match="approved, not pending"):
        approve(s.brain, run, ids[:1], config=s.config, now=NOW)
    logged = s.brain.conn.execute(
        "SELECT actor FROM raw_log WHERE json_extract(data, '$.change') = 'action_approved'"
    ).fetchall()
    assert [row["actor"] for row in logged] == ["owner", "owner"]


def test_a_rejected_action_never_runs(tmp_path: Path, config: AppConfig) -> None:
    s = setup(tmp_path, config)
    ids = pending(s)
    with s.owner_run() as run:
        reject(s.brain, run, ids[:1], now=NOW)
        with pytest.raises(Exception, match="rejected, not pending"):
            approve(s.brain, run, ids[:1], config=s.config, now=NOW)
    assert moves(s) == []


# --- running approved moves ---------------------------------------------------------------


def approve_all(s: Setup) -> list[int]:
    ids = pending(s)
    with s.owner_run() as run:
        approve(s.brain, run, ids, config=s.config, now=NOW)
    return ids


def test_an_approved_move_is_made_once_and_recorded(tmp_path: Path, config: AppConfig) -> None:
    s = setup(tmp_path, config)
    ids = approve_all(s)
    report = s.worker("w").run_once()
    assert report is not None
    assert report.status == "done", report
    assert report.counts == {"moved": 4, "stale": 0}
    assert len(moves(s)) == 4
    assert all(action(s.brain, i).status == "done" for i in ids)
    moved = {(m.folder, m.uid): m.moved_to for m in messages(s.brain) if m.moved_to}
    assert sorted(moved.values()) == sorted(action(s.brain, i).target for i in ids)
    run = s.brain.conn.execute("SELECT dry_run FROM runs WHERE id = ?", (report.run_id,)).fetchone()
    assert run["dry_run"] == 0
    assert {e.status for e in store.events(s.brain)} == {EventStatus.DONE}


def test_an_email_the_owner_moved_first_makes_the_action_stale(
    tmp_path: Path, config: AppConfig
) -> None:
    s = setup(tmp_path, config)
    ids = approve_all(s)
    first = action(s.brain, ids[0])
    s.imap.owner_moves(first.folder, first.uid, "Archive")
    s.worker("w").run_once()
    assert action(s.brain, ids[0]).status == "stale"
    assert action(s.brain, ids[0]).reason == "no longer in its folder"
    assert len(moves(s)) == 3


def test_a_changed_uidvalidity_makes_every_action_stale(tmp_path: Path, config: AppConfig) -> None:
    s = setup(tmp_path, config)
    ids = approve_all(s)
    s.imap.uidvalidity += 1
    s.worker("w").run_once()
    assert {action(s.brain, i).reason for i in ids} == {"the folder changed UIDVALIDITY"}
    assert moves(s) == []


def test_live_moves_turned_off_after_approval_move_nothing(
    tmp_path: Path, config: AppConfig
) -> None:
    s = setup(tmp_path, config)
    ids = approve_all(s)
    s.config = replace(s.config, triage=replace(s.config.triage, allow_moves=False))
    report = s.worker("w").run_once()
    assert report is not None
    assert report.counts == {"moved": 0, "stale": 4}
    assert {action(s.brain, i).reason for i in ids} == {"live moves are off"}
    assert moves(s) == []
    assert not any(c.startswith("SELECT") for c in s.imap.commands[-10:])


def test_a_worker_killed_after_the_move_never_moves_twice(
    tmp_path: Path, config: AppConfig
) -> None:
    s = setup(tmp_path, config)
    ids = approve_all(s)
    real_uid = s.imap.uid

    def move_then_die(command: str, *args: Any) -> Any:
        answer = real_uid(command, *args)
        if command == "MOVE":
            raise Killed
        return answer

    s.imap.uid = move_then_die  # type: ignore[method-assign]
    with pytest.raises(Killed):
        s.worker("crashed", pid=4_194_304).run_once()
    s.imap.uid = real_uid  # type: ignore[method-assign]
    assert action(s.brain, ids[0]).status == "executing"
    report = s.worker("restarted").run_once()
    assert report is not None
    assert report.counts == {"moved": 4, "stale": 0}
    assert len(moves(s)) == 4  # one each: the crashed move is found in its target, not redone
    assert action(s.brain, ids[0]).reason == "moved before a crash"
    assert all(action(s.brain, i).status == "done" for i in ids)


# --- the nudge and the migration ----------------------------------------------------------


def test_waiting_actions_are_counted_never_described() -> None:
    assert message(emails=0, jobs=0, actions=2) == "2 actions wait for you, check Hugo."
    assert (
        message(emails=1, jobs=0, actions=1)
        == "1 email needs you and 1 action waits for you, check Hugo."
    )


def test_migration_9_keeps_every_row_and_id(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    migrate(conn, target=8)
    conn.executescript(
        """
        INSERT INTO runs VALUES ('r1', 'runtime', 1, 'a', 'b', 'done');
        INSERT INTO events (id, source, source_id, kind, payload, status, created_at,
            not_before, updated_at) VALUES (7, 'mail', 'INBOX:1:2', 'new_mail', '{}',
            'pending', 'a', 'a', 'a');
        INSERT INTO event_runs VALUES (7, 'r1', 1);
        INSERT INTO outbox VALUES (3, 'r1', '1 email needs you, check Hugo', 'pending', 'a',
            NULL);
        INSERT INTO reported VALUES (5, 'email_needs_owner', 'yahoo:INBOX:1:2', '<m>', 3, 'a');
        INSERT INTO notify_sends (id, channel, status, emails, jobs, not_before, created_at,
            updated_at, sent_at) VALUES (4, 'discord', 'sent', 1, 0, 'a', 'a', 'a', 'a');
        INSERT INTO notify_items VALUES (3, 4);
        """
    )
    assert migrate(conn) == SCHEMA_VERSION
    assert conn.execute("SELECT id, kind FROM events").fetchall()[0][:] == (7, "new_mail")
    assert conn.execute("SELECT id FROM reported").fetchone()[0] == 5
    assert tuple(conn.execute("SELECT id, actions FROM notify_sends").fetchone()) == (4, 0)
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    sequences = dict(conn.execute("SELECT name, seq FROM sqlite_sequence").fetchall())
    assert (sequences["events"], sequences["reported"], sequences["notify_sends"]) == (7, 5, 4)
    conn.execute(
        "INSERT INTO events (source, source_id, kind, payload, status, created_at, not_before, "
        "updated_at) VALUES ('owner', 'action:1', 'action_approved', '{}', 'pending', 'a', 'a', "
        "'a')"
    )
    assert conn.execute("SELECT max(id) FROM events").fetchone()[0] == 8


def test_the_actions_commands(tmp_path: Path, config: AppConfig, capsys: Any) -> None:
    s = setup(tmp_path / "w", config)
    s.brain.close()
    path = tmp_path / "hugo.toml"
    path.write_text(CONFIG.replace('data_dir = "data"', f'data_dir = "{tmp_path / "w"}"'))
    out = io.StringIO()
    assert main(["--config", str(path), "actions", "list"], out=out) == 0
    listed = out.getvalue()
    assert listed.count("[pending]") == 4
    assert "cannot be approved" in listed
    assert main(["--config", str(path), "actions", "approve", "--all"], out=io.StringIO()) == 1
    assert "live moves are off" in capsys.readouterr().err
    assert main(["--config", str(path), "actions", "reject", "1"], out=io.StringIO()) == 0
    out = io.StringIO()
    main(["--config", str(path), "actions", "list", "--all"], out=out)
    assert "[rejected]" in out.getvalue()
