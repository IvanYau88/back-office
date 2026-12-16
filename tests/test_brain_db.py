"""The schema's own rules, checked with raw SQL so no Python code can be what enforces them."""

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from hugo import legacy
from hugo.brain.db import _MIGRATIONS, SCHEMA_VERSION, BrainError, connect, migrate

OLD_WROTE_TO = next(old for old, new in legacy.KEYS.items() if new == "owner_wrote_to")


def open_db(tmp_path: Path) -> sqlite3.Connection:
    conn = connect(tmp_path / "data" / "state.db")
    conn.execute(
        "INSERT INTO runs (id, skill, dry_run, started_at, status) "
        "VALUES ('r1', 'test', 1, '2026-12-12T00:00:00Z', 'running')"
    )
    return conn


def add_log(conn: sqlite3.Connection, data: str = "{}") -> None:
    conn.execute(
        "INSERT INTO raw_log (at, run_id, kind, actor, data) "
        "VALUES ('2026-12-12T00:00:00Z', 'r1', 'decision', 'hugo', ?)",
        (data,),
    )


def test_connect_creates_the_folder_and_the_current_schema(tmp_path: Path) -> None:
    conn = connect(tmp_path / "data" / "state.db")
    assert (tmp_path / "data" / "state.db").is_file()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"runs", "raw_log", "episodes", "facts", "lessons", "lesson_runs"} <= tables


def test_reopening_keeps_the_data(tmp_path: Path) -> None:
    conn = open_db(tmp_path)
    add_log(conn)
    conn.close()
    again = connect(tmp_path / "data" / "state.db")
    assert again.execute("SELECT count(*) FROM raw_log").fetchone()[0] == 1


def test_a_newer_schema_is_refused(tmp_path: Path) -> None:
    conn = connect(tmp_path / "state.db")
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()
    with pytest.raises(BrainError, match="newer than this code"):
        connect(tmp_path / "state.db")


def test_raw_log_refuses_update(tmp_path: Path) -> None:
    conn = open_db(tmp_path)
    add_log(conn)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE raw_log SET kind = 'outcome'")


def test_raw_log_refuses_delete(tmp_path: Path) -> None:
    conn = open_db(tmp_path)
    add_log(conn)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("DELETE FROM raw_log")
    assert conn.execute("SELECT count(*) FROM raw_log").fetchone()[0] == 1


def test_raw_log_refuses_invalid_json_and_unknown_kinds(tmp_path: Path) -> None:
    conn = open_db(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        add_log(conn, data="{not json")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO raw_log (at, run_id, kind, actor) VALUES ('t', 'r1', 'deleted', 'code')"
        )


def test_raw_log_needs_a_real_run(tmp_path: Path) -> None:
    conn = open_db(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO raw_log (at, run_id, kind, actor) VALUES ('t', 'nope', 'action', 'code')"
        )


def test_only_the_owner_can_promote_a_lesson(tmp_path: Path) -> None:
    conn = open_db(tmp_path)
    conn.execute(
        "INSERT INTO lessons (statement, scope, kind, status, produced_by, created_at) "
        "VALUES ('s', 'general', 'guidance', 'candidate', 'test', 't')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "UPDATE lessons SET status = 'promoted', promoted_by = 'hugo', promoted_at = 't'"
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE lessons SET status = 'promoted', promoted_at = 't'")
    conn.execute("UPDATE lessons SET status = 'promoted', promoted_by = 'owner', promoted_at = 't'")


def test_a_rule_lesson_must_carry_its_rule(tmp_path: Path) -> None:
    conn = open_db(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO lessons (statement, scope, kind, status, produced_by, created_at) "
            "VALUES ('s', 'general', 'rule', 'candidate', 'test', 't')"
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO lessons (statement, scope, kind, rule, status, produced_by, created_at) "
            "VALUES ('s', 'general', 'guidance', '{}', 'candidate', 'test', 't')"
        )


def test_strict_tables_refuse_the_wrong_type(tmp_path: Path) -> None:
    conn = open_db(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO runs (id, skill, dry_run, started_at, status) "
            "VALUES ('r2', 'test', 'yes', 't', 'running')"
        )


def test_an_approved_fact_needs_its_approval_time(tmp_path: Path) -> None:
    conn = open_db(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO facts (statement, scope, source, status, created_at, run_id) "
            "VALUES ('s', 'general', 'hugo', 'approved', 't', 'r1')"
        )


def test_a_new_brain_is_readable_by_its_owner_only(tmp_path: Path) -> None:
    connect(tmp_path / "data" / "state.db").execute("SELECT 1")
    assert (tmp_path / "data").stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "data" / "state.db").stat().st_mode & 0o777 == 0o600


def test_sender_history_cached_before_migration_3_is_marked_stale(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    conn = sqlite3.connect(path, isolation_level=None)
    for script in _MIGRATIONS[:2]:
        conn.executescript(script)
    conn.execute("PRAGMA user_version = 2")
    conn.execute(
        f"INSERT INTO senders (address, domain, {OLD_WROTE_TO}, received, checked_at) "
        "VALUES ('sam@mail.example', 'mail.example', 1, 4, '2026-12-12T00:00:00Z')"
    )
    conn.close()
    conn = connect(path)
    row = conn.execute("SELECT received, history_version FROM senders").fetchone()
    assert tuple(row) == (4, 1)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE senders SET history_version = 0")


# --- migration 4: the owner is a role --------------------------------------------------------

OLD = legacy.OLD_OWNER
OLD_NEEDS = legacy.OLD_NEEDS_OWNER
OLD_HIDDEN = next(old for old, new in legacy.KEYS.items() if new == "hidden_from_owner")
MIGRATED = ("runs", "raw_log", "episodes", "facts", "lessons", "lesson_runs", "messages", "senders")


def schema_v1_database(path: Path) -> sqlite3.Connection:
    """A state.db as schema v1 to v3 wrote it, holding every old value migration 4 maps."""
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    for script in _MIGRATIONS[:3]:
        conn.executescript(script)
    conn.execute("PRAGMA user_version = 3")
    at = "'2026-12-12T00:00:00Z'"
    conn.executescript(
        f"""
        INSERT INTO runs (id, skill, dry_run, started_at, status)
            VALUES ('r1', 'cli', 0, {at}, 'done'), ('r2', 'yahoo-triage', 1, {at}, 'done');
        INSERT INTO raw_log (id, at, run_id, kind, actor, data) VALUES
            (1, {at}, 'r1', 'run_started', 'code', '{{"dry_run":false}}'),
            (2, {at}, 'r1', 'memory_change', '{OLD}', '{{"change":"fact_added"}}'),
            (3, {at}, 'r2', '{OLD_NEEDS}', 'code', '{{"status":"{OLD_NEEDS}","attempts":3}}'),
            (4, {at}, 'r2', 'outcome', 'code', '{{"{OLD_HIDDEN}":1,"eval_correct":80}}'),
            (9, {at}, 'r2', 'decision', 'hugo', '{{"note":"{OLD} wrote"}}');
        INSERT INTO episodes (id, at, kind, summary, run_id, log_id)
            VALUES (1, {at}, 'correction', 'A correction.', 'r1', 2);
        INSERT INTO facts (id, statement, scope, source, status, created_at, approved_at, run_id)
            VALUES (5, 'Lee is my dentist.', 'general', '{OLD}', 'approved', {at}, {at}, 'r1'),
                   (6, 'School mail is real.', 'general', 'hugo', 'proposed', {at}, NULL, 'r2');
        INSERT INTO lessons (id, statement, scope, kind, status, produced_by, created_at,
                             promoted_at, promoted_by)
            VALUES (7, 'Keep school mail.', 'general', 'guidance', 'promoted', 'review',
                    {at}, {at}, '{OLD}');
        INSERT INTO lesson_runs (lesson_id, run_id) VALUES (7, 'r2');
        INSERT INTO senders (address, domain, {OLD_WROTE_TO}, received, checked_at)
            VALUES ('sam@mail.example', 'mail.example', 2, 4, {at});
        INSERT INTO messages (id, account, folder, uidvalidity, uid, status, decided_by, run_id,
                              updated_at)
            VALUES (40, 'yahoo', 'INBOX', 1, 10, '{OLD_NEEDS}', 'none', 'r2', {at}),
                   (41, 'yahoo', 'INBOX', 1, 11, 'labelled', 'model', 'r2', {at});
        """
    )
    # Ids that were used and are gone must never come back.
    conn.execute("UPDATE sqlite_sequence SET seq = 50 WHERE name = 'messages'")
    return conn


def counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in MIGRATED
    }


def test_migration_4_maps_every_row_of_a_schema_v1_database(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    old = schema_v1_database(path)
    before = counts(old)
    old.close()

    conn = connect(path)

    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    after = counts(conn)
    # One run and one memory_change entry record the migration; every other count is the same.
    assert after == {**before, "runs": before["runs"] + 1, "raw_log": before["raw_log"] + 1}
    log = {row["id"]: row for row in conn.execute("SELECT * FROM raw_log")}
    assert [(log[i]["kind"], log[i]["actor"]) for i in (1, 2, 3)] == [
        ("run_started", "code"),
        ("memory_change", "owner"),
        ("needs_owner", "code"),
    ]
    assert json.loads(log[3]["data"]) == {"status": "needs_owner", "attempts": 3}
    assert json.loads(log[4]["data"]) == {"hidden_from_owner": 1, "eval_correct": 80}
    assert json.loads(log[9]["data"]) == {"note": f"{OLD} wrote"}  # free text is left alone
    record = conn.execute("SELECT * FROM raw_log WHERE id > 9").fetchone()
    assert (record["kind"], record["actor"], record["run_id"]) == (
        "memory_change",
        "code",
        "run-migration-4",
    )
    assert json.loads(record["data"]) == {
        "change": "roles_renamed",
        "schema_version": 4,
        "raw_log": 5,
        "facts": 2,
        "lessons": 1,
        "messages": 2,
    }
    facts = conn.execute("SELECT id, source FROM facts ORDER BY id").fetchall()
    assert [tuple(row) for row in facts] == [(5, "owner"), (6, "hugo")]
    lesson = conn.execute("SELECT id, promoted_by FROM lessons").fetchone()
    assert tuple(lesson) == (7, "owner")
    statuses = conn.execute("SELECT id, status FROM messages ORDER BY id").fetchall()
    assert [tuple(row) for row in statuses] == [(40, "needs_owner"), (41, "labelled")]
    sender = conn.execute("SELECT owner_wrote_to, received FROM senders").fetchone()
    assert tuple(sender) == (2, 4)
    assert conn.execute("SELECT log_id FROM episodes").fetchone()[0] == 2
    sequence = dict(conn.execute("SELECT name, seq FROM sqlite_sequence").fetchall())
    assert sequence["messages"] == 50
    assert sequence["facts"] == 6


def test_after_migration_4_raw_log_is_still_append_only(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    schema_v1_database(path).close()
    conn = connect(path)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE raw_log SET kind = 'action' WHERE id = 1")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM raw_log WHERE id = 1")
    assert conn.execute("SELECT count(*) FROM raw_log").fetchone()[0] == 6


def test_after_migration_4_the_old_values_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    schema_v1_database(path).close()
    conn = connect(path)
    refused = [
        f"INSERT INTO raw_log (at, run_id, kind, actor) VALUES ('t', 'r1', 'action', '{OLD}')",
        f"INSERT INTO raw_log (at, run_id, kind, actor) VALUES ('t', 'r1', '{OLD_NEEDS}', 'code')",
        "INSERT INTO facts (statement, scope, source, status, created_at, run_id) "
        f"VALUES ('s', 'general', '{OLD}', 'proposed', 't', 'r1')",
        f"UPDATE lessons SET promoted_by = '{OLD}'",
        f"UPDATE messages SET status = '{OLD_NEEDS}'",
    ]
    for statement in refused:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(statement)


def test_a_migration_that_breaks_a_reference_is_rolled_back(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    old = schema_v1_database(path)
    old.execute("PRAGMA foreign_keys = OFF")
    old.execute(
        "INSERT INTO episodes (at, kind, summary, run_id) VALUES ('t', 'x', 'Orphan.', 'gone')"
    )
    old.close()
    with pytest.raises(BrainError, match="migration 4 would leave 1 broken reference"):
        connect(path)
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
    assert conn.execute(f"SELECT count(*) FROM raw_log WHERE actor = '{OLD}'").fetchone()[0] == 1


def test_a_new_brain_has_no_migration_run(tmp_path: Path) -> None:
    conn = connect(tmp_path / "state.db")
    assert conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM raw_log").fetchone()[0] == 0


def test_the_owner_profile_holds_one_row_at_most(tmp_path: Path) -> None:
    conn = open_db(tmp_path)
    conn.execute(
        "INSERT INTO owner (id, display_name, updated_at, run_id) VALUES (1, 'Sam', 't', 'r1')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO owner (id, updated_at, run_id) VALUES (2, 't', 'r1')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE owner SET display_name = ''")


def test_two_processes_opening_an_old_file_at_once_migrate_it_once(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    first = sqlite3.connect(path, isolation_level=None)
    migrate(first, target=SCHEMA_VERSION - 1)

    class LateProcess:
        """Read the old version, then waited for the lock while the first process migrated."""

        def __init__(self) -> None:
            self.conn = sqlite3.connect(path, isolation_level=None)
            self.stale = True

        def execute(self, sql: str, *args: Any) -> Any:
            if sql == "PRAGMA user_version" and self.stale:
                self.stale = False
                migrate(first)
                return self.conn.execute("SELECT ?", (SCHEMA_VERSION - 1,))
            return self.conn.execute(sql, *args)

    late = LateProcess()
    assert migrate(late) == SCHEMA_VERSION  # type: ignore[arg-type]
    assert late.conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


# --- migration 13: display names and excerpts --------------------------------------------------


def test_migration_13_keeps_ledger_rows_without_names_or_excerpts(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "state.db", isolation_level=None)
    conn.row_factory = sqlite3.Row
    migrate(conn, target=12)
    conn.executescript(
        """
        INSERT INTO runs (id, skill, started_at, status, dry_run)
            VALUES ('r1', 'yahoo-triage', '2026-12-12T00:00:00Z', 'done', 1);
        INSERT INTO messages (account, folder, uidvalidity, uid, message_id, sender, sent_at,
            label, status, decided_by, run_id, updated_at, subject)
            VALUES ('yahoo', 'INBOX', 7, 40, '<m@x>', 'sam@mail.example', '', 'personal',
            'labelled', 'model', 'r1', '2026-12-12T00:00:00Z', 'Dinner Friday?');
        """
    )
    assert migrate(conn, target=13) == 13
    row = conn.execute("SELECT * FROM messages").fetchone()
    assert (row["uid"], row["sender"], row["subject"], row["label"]) == (
        40,
        "sam@mail.example",
        "Dinner Friday?",
        "personal",
    )
    assert (row["sender_name"], row["excerpt"]) == ("", None)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE messages SET excerpt = ?", ("x" * 201,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE messages SET sender_name = ?", ("x" * 101,))
