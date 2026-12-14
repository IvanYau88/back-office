"""The schema's own rules, checked with raw SQL so no Python code can be what enforces them."""

import sqlite3
from pathlib import Path

import pytest

from hugo.brain.db import _MIGRATIONS, SCHEMA_VERSION, BrainError, connect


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


def test_only_zoe_can_promote_a_lesson(tmp_path: Path) -> None:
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
    conn.execute("UPDATE lessons SET status = 'promoted', promoted_by = 'zoe', promoted_at = 't'")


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
        "INSERT INTO senders (address, domain, zoe_wrote_to, received, checked_at) "
        "VALUES ('sam@mail.example', 'mail.example', 1, 4, '2026-12-12T00:00:00Z')"
    )
    conn.close()
    conn = connect(path)
    row = conn.execute("SELECT received, history_version FROM senders").fetchone()
    assert tuple(row) == (4, 1)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE senders SET history_version = 0")
