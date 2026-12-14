"""The brain's SQLite file, `data/state.db`: its schema and how it is opened.

The schema enforces the rules that must not depend on the code that calls it:

- `raw_log` is append-only. Triggers refuse every UPDATE and DELETE on it.
- A lesson can only be promoted by Zoe. Checks use `IS`, because SQL lets a CHECK pass on NULL.
- Every JSON column holds valid JSON, and every table is STRICT, so a wrong type is refused.

Migrations are numbered and run in order inside one transaction each, and
`PRAGMA user_version` records the last one applied.
"""

import sqlite3
from pathlib import Path

_MIGRATIONS: tuple[str, ...] = (
    # 1: the first schema.
    """
    CREATE TABLE runs (
        id          TEXT PRIMARY KEY,
        skill       TEXT NOT NULL,
        dry_run     INTEGER NOT NULL CHECK (dry_run IN (0, 1)),
        started_at  TEXT NOT NULL,
        finished_at TEXT,
        status      TEXT NOT NULL CHECK (status IN ('running', 'done', 'failed'))
    ) STRICT;

    CREATE TABLE raw_log (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        at       TEXT NOT NULL,
        run_id   TEXT NOT NULL REFERENCES runs (id),
        kind     TEXT NOT NULL CHECK (kind IN (
                     'run_started', 'run_finished', 'decision', 'action', 'outcome',
                     'check_failed', 'needs_zoe', 'correction', 'memory_change',
                     'lesson_fired')),
        actor    TEXT NOT NULL CHECK (actor IN ('hugo', 'code', 'zoe')),
        skill    TEXT,
        item_ref TEXT,
        data     TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(data))
    ) STRICT;
    CREATE INDEX raw_log_run ON raw_log (run_id);
    CREATE INDEX raw_log_item ON raw_log (item_ref);

    CREATE TRIGGER raw_log_no_update BEFORE UPDATE ON raw_log
    BEGIN SELECT RAISE(ABORT, 'raw_log is append-only'); END;
    CREATE TRIGGER raw_log_no_delete BEFORE DELETE ON raw_log
    BEGIN SELECT RAISE(ABORT, 'raw_log is append-only'); END;

    CREATE TABLE episodes (
        id      INTEGER PRIMARY KEY AUTOINCREMENT,
        at      TEXT NOT NULL,
        kind    TEXT NOT NULL,
        summary TEXT NOT NULL CHECK (length(summary) BETWEEN 1 AND 300),
        scopes  TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(scopes)),
        run_id  TEXT NOT NULL REFERENCES runs (id),
        log_id  INTEGER REFERENCES raw_log (id)
    ) STRICT;
    CREATE INDEX episodes_at ON episodes (at);

    CREATE TABLE facts (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        statement   TEXT NOT NULL CHECK (length(statement) BETWEEN 1 AND 500),
        scope       TEXT NOT NULL,
        source      TEXT NOT NULL CHECK (source IN ('zoe', 'hugo')),
        status      TEXT NOT NULL CHECK (status IN ('proposed', 'approved', 'retired')),
        created_at  TEXT NOT NULL,
        approved_at TEXT,
        retired_at  TEXT,
        run_id      TEXT NOT NULL REFERENCES runs (id),
        CHECK (status != 'approved' OR approved_at IS NOT NULL),
        CHECK (status != 'retired' OR retired_at IS NOT NULL)
    ) STRICT;
    CREATE INDEX facts_scope ON facts (scope, status);

    CREATE TABLE lessons (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        statement     TEXT NOT NULL CHECK (length(statement) BETWEEN 1 AND 500),
        scope         TEXT NOT NULL,
        kind          TEXT NOT NULL CHECK (kind IN ('rule', 'guidance')),
        rule          TEXT CHECK (rule IS NULL OR json_valid(rule)),
        status        TEXT NOT NULL CHECK (status IN ('candidate', 'promoted', 'retired')),
        produced_by   TEXT NOT NULL,
        created_at    TEXT NOT NULL,
        promoted_at   TEXT,
        promoted_by   TEXT,
        retired_at    TEXT,
        fired_count   INTEGER NOT NULL DEFAULT 0 CHECK (fired_count >= 0),
        last_fired_at TEXT,
        CHECK ((kind = 'rule') = (rule IS NOT NULL)),
        CHECK (status != 'promoted' OR (promoted_by IS 'zoe' AND promoted_at IS NOT NULL)),
        CHECK (status != 'retired' OR retired_at IS NOT NULL)
    ) STRICT;
    CREATE INDEX lessons_scope ON lessons (scope, status);

    CREATE TABLE lesson_runs (
        lesson_id INTEGER NOT NULL REFERENCES lessons (id),
        run_id    TEXT NOT NULL REFERENCES runs (id),
        PRIMARY KEY (lesson_id, run_id)
    ) STRICT;
    """,
    # 2: mail triage. Operational state, not memory: the history is in raw_log.
    """
    CREATE TABLE senders (
        address      TEXT PRIMARY KEY,
        domain       TEXT NOT NULL,
        zoe_wrote_to INTEGER CHECK (zoe_wrote_to IS NULL OR zoe_wrote_to >= 0),
        received     INTEGER CHECK (received IS NULL OR received >= 0),
        checked_at   TEXT NOT NULL
    ) STRICT;

    CREATE TABLE messages (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        account        TEXT NOT NULL,
        folder         TEXT NOT NULL,
        uidvalidity    INTEGER NOT NULL,
        uid            INTEGER NOT NULL,
        message_id     TEXT NOT NULL DEFAULT '',
        in_reply_to    TEXT NOT NULL DEFAULT '',
        sender         TEXT NOT NULL DEFAULT '',
        sent_at        TEXT NOT NULL DEFAULT '',
        label          TEXT,
        status         TEXT NOT NULL CHECK (status IN ('labelled', 'needs_zoe', 'model_error')),
        decided_by     TEXT NOT NULL CHECK (decided_by IN ('model', 'code', 'none')),
        planned_folder TEXT,
        moved_to       TEXT,
        run_id         TEXT NOT NULL REFERENCES runs (id),
        updated_at     TEXT NOT NULL,
        UNIQUE (account, folder, uidvalidity, uid)
    ) STRICT;
    CREATE INDEX messages_message_id ON messages (message_id);
    CREATE INDEX messages_sender ON messages (sender);
    """,
    # 3: which way a sender's history was counted. Rows from before it count as version 1,
    # which left out the Archive folder, so the cache treats them as stale.
    """
    ALTER TABLE senders ADD COLUMN history_version INTEGER NOT NULL DEFAULT 1
        CHECK (history_version >= 1);
    """,
)

SCHEMA_VERSION = len(_MIGRATIONS)


class BrainError(Exception):
    """The brain file cannot be opened, is newer than this code, or refused a change."""


def connect(path: Path) -> sqlite3.Connection:
    """Open `path`, creating it and its folder if needed, and bring the schema up to date.

    A new folder and a new file are readable by their owner only, because they hold personal
    data. SQLite gives its `-wal` and `-shm` files the database file's permissions.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():
        path.touch(mode=0o600)
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> int:
    """Apply every migration newer than the file's `user_version`. Returns the new version."""
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version > SCHEMA_VERSION:
        raise BrainError(
            f"state.db is at schema version {version}, newer than this code ({SCHEMA_VERSION})"
        )
    for number in range(version + 1, SCHEMA_VERSION + 1):
        conn.execute("BEGIN IMMEDIATE")
        try:
            for statement in _split(_MIGRATIONS[number - 1]):
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {number}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return SCHEMA_VERSION


def _split(script: str) -> list[str]:
    """The statements of one migration, keeping each trigger body whole."""
    statements: list[str] = []
    current: list[str] = []
    for line in script.strip().splitlines():
        current.append(line)
        candidate = "\n".join(current).strip()
        if candidate.endswith(";") and sqlite3.complete_statement(candidate):
            statements.append(candidate)
            current = []
    if "\n".join(current).strip():
        raise BrainError("a migration ends with an incomplete statement")
    return statements
