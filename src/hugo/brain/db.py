"""The brain's SQLite file, `data/state.db`: its schema and how it is opened.

The schema enforces the rules that must not depend on the code that calls it:

- `raw_log` is append-only. Triggers refuse every UPDATE and DELETE on it.
- A lesson can only be promoted by the owner. Checks use `IS`, because SQL lets a CHECK pass on
  NULL.
- Every JSON column holds valid JSON, and every table is STRICT, so a wrong type is refused.

Migrations are numbered and run in order inside one transaction each, and
`PRAGMA user_version` records the last one applied. An applied migration is never edited:
a change is a new one. Foreign keys are off while migrations run, as SQLite's table rebuild
procedure needs, and each migration must leave `PRAGMA foreign_key_check` clean to commit.
"""

import sqlite3
from pathlib import Path

from hugo.legacy import KEYS, OLD_NEEDS_OWNER, OLD_OWNER

_NOW = "strftime('%Y-%m-%dT%H:%M:%SZ', 'now')"


def _keep_sequence(table: str) -> str:
    """Carry `table`'s AUTOINCREMENT counter to `new_<table>`, so no id is ever reused."""
    return f"""
    DELETE FROM sqlite_sequence WHERE name = 'new_{table}';
    INSERT INTO sqlite_sequence (name, seq)
        SELECT 'new_{table}', seq FROM sqlite_sequence WHERE name = '{table}';
    """


def _rename_log_key(old: str, new: str) -> str:
    """Rename one top-level key in `new_raw_log.data`, keeping its value and JSON type."""
    return f"""
    UPDATE new_raw_log SET data = json_remove(json_set(data, '$.{new}', json(data -> '$.{old}')),
        '$.{old}')
        WHERE json_type(data, '$.{old}') IS NOT NULL;
    """


# 4: the owner is a role, not a name. raw_log, facts, lessons, and messages are rebuilt with
# CHECKs for the new values and every row is copied with its id, mapped by `hugo.legacy`.
# raw_log's append-only triggers are recreated in the same transaction, and one memory_change
# entry, in a run of its own, records the migration when there was anything to migrate.
_ROLE_MIGRATION = (
    f"""
    CREATE TABLE new_raw_log (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        at       TEXT NOT NULL,
        run_id   TEXT NOT NULL REFERENCES runs (id),
        kind     TEXT NOT NULL CHECK (kind IN (
                     'run_started', 'run_finished', 'decision', 'action', 'outcome',
                     'check_failed', 'needs_owner', 'correction', 'memory_change',
                     'lesson_fired')),
        actor    TEXT NOT NULL CHECK (actor IN ('hugo', 'code', 'owner')),
        skill    TEXT,
        item_ref TEXT,
        data     TEXT NOT NULL DEFAULT '{{}}' CHECK (json_valid(data))
    ) STRICT;
    INSERT INTO new_raw_log (id, at, run_id, kind, actor, skill, item_ref, data)
        SELECT id, at, run_id,
               CASE kind WHEN '{OLD_NEEDS_OWNER}' THEN 'needs_owner' ELSE kind END,
               CASE actor WHEN '{OLD_OWNER}' THEN 'owner' ELSE actor END,
               skill, item_ref, data
        FROM raw_log ORDER BY id;
    UPDATE new_raw_log SET data = json_set(data, '$.status', 'needs_owner')
        WHERE json_extract(data, '$.status') IS '{OLD_NEEDS_OWNER}';
    """
    + "".join(_rename_log_key(old, new) for old, new in KEYS.items())
    + _keep_sequence("raw_log")
    + f"""
    DROP TABLE raw_log;
    ALTER TABLE new_raw_log RENAME TO raw_log;
    CREATE INDEX raw_log_run ON raw_log (run_id);
    CREATE INDEX raw_log_item ON raw_log (item_ref);
    CREATE TRIGGER raw_log_no_update BEFORE UPDATE ON raw_log
    BEGIN SELECT RAISE(ABORT, 'raw_log is append-only'); END;
    CREATE TRIGGER raw_log_no_delete BEFORE DELETE ON raw_log
    BEGIN SELECT RAISE(ABORT, 'raw_log is append-only'); END;

    CREATE TABLE new_facts (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        statement   TEXT NOT NULL CHECK (length(statement) BETWEEN 1 AND 500),
        scope       TEXT NOT NULL,
        source      TEXT NOT NULL CHECK (source IN ('owner', 'hugo')),
        status      TEXT NOT NULL CHECK (status IN ('proposed', 'approved', 'retired')),
        created_at  TEXT NOT NULL,
        approved_at TEXT,
        retired_at  TEXT,
        run_id      TEXT NOT NULL REFERENCES runs (id),
        CHECK (status != 'approved' OR approved_at IS NOT NULL),
        CHECK (status != 'retired' OR retired_at IS NOT NULL)
    ) STRICT;
    INSERT INTO new_facts (id, statement, scope, source, status, created_at, approved_at,
                           retired_at, run_id)
        SELECT id, statement, scope,
               CASE source WHEN '{OLD_OWNER}' THEN 'owner' ELSE source END,
               status, created_at, approved_at, retired_at, run_id
        FROM facts ORDER BY id;
    """
    + _keep_sequence("facts")
    + f"""
    DROP TABLE facts;
    ALTER TABLE new_facts RENAME TO facts;
    CREATE INDEX facts_scope ON facts (scope, status);

    CREATE TABLE new_lessons (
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
        CHECK (status != 'promoted' OR (promoted_by IS 'owner' AND promoted_at IS NOT NULL)),
        CHECK (status != 'retired' OR retired_at IS NOT NULL)
    ) STRICT;
    INSERT INTO new_lessons (id, statement, scope, kind, rule, status, produced_by, created_at,
                             promoted_at, promoted_by, retired_at, fired_count, last_fired_at)
        SELECT id, statement, scope, kind, rule, status,
               CASE produced_by WHEN '{OLD_OWNER}' THEN 'owner' ELSE produced_by END,
               created_at, promoted_at,
               CASE promoted_by WHEN '{OLD_OWNER}' THEN 'owner' ELSE promoted_by END,
               retired_at, fired_count, last_fired_at
        FROM lessons ORDER BY id;
    """
    + _keep_sequence("lessons")
    + f"""
    DROP TABLE lessons;
    ALTER TABLE new_lessons RENAME TO lessons;
    CREATE INDEX lessons_scope ON lessons (scope, status);

    CREATE TABLE new_messages (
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
        status         TEXT NOT NULL CHECK (status IN ('labelled', 'needs_owner', 'model_error')),
        decided_by     TEXT NOT NULL CHECK (decided_by IN ('model', 'code', 'none')),
        planned_folder TEXT,
        moved_to       TEXT,
        run_id         TEXT NOT NULL REFERENCES runs (id),
        updated_at     TEXT NOT NULL,
        UNIQUE (account, folder, uidvalidity, uid)
    ) STRICT;
    INSERT INTO new_messages (id, account, folder, uidvalidity, uid, message_id, in_reply_to,
                              sender, sent_at, label, status, decided_by, planned_folder,
                              moved_to, run_id, updated_at)
        SELECT id, account, folder, uidvalidity, uid, message_id, in_reply_to, sender, sent_at,
               label, CASE status WHEN '{OLD_NEEDS_OWNER}' THEN 'needs_owner' ELSE status END,
               decided_by, planned_folder, moved_to, run_id, updated_at
        FROM messages ORDER BY id;
    """
    + _keep_sequence("messages")
    + f"""
    DROP TABLE messages;
    ALTER TABLE new_messages RENAME TO messages;
    CREATE INDEX messages_message_id ON messages (message_id);
    CREATE INDEX messages_sender ON messages (sender);

    ALTER TABLE senders RENAME COLUMN {OLD_OWNER}_wrote_to TO owner_wrote_to;

    INSERT INTO runs (id, skill, dry_run, started_at, finished_at, status)
        SELECT 'run-migration-4', 'migration', 0, {_NOW}, {_NOW}, 'done'
        WHERE EXISTS (SELECT 1 FROM runs);
    INSERT INTO raw_log (at, run_id, kind, actor, skill, item_ref, data)
        SELECT {_NOW}, id, 'memory_change', 'code', 'migration', 'schema:4',
               json_object('change', 'roles_renamed', 'schema_version', 4,
                           'raw_log', (SELECT count(*) FROM raw_log),
                           'facts', (SELECT count(*) FROM facts),
                           'lessons', (SELECT count(*) FROM lessons),
                           'messages', (SELECT count(*) FROM messages))
        FROM runs WHERE id = 'run-migration-4';
    """
)


# 9: see _MIGRATIONS. Rebuilt tables keep every row, id, and AUTOINCREMENT counter.
_APPROVALS_MIGRATION = (
    """
    CREATE TABLE new_events (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        source     TEXT NOT NULL CHECK (source IN ('timer', 'mail', 'owner')),
        source_id  TEXT NOT NULL CHECK (length(source_id) BETWEEN 1 AND 200),
        kind       TEXT NOT NULL CHECK (kind IN ('triage_nightly', 'new_mail',
                                                 'action_approved')),
        payload    TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload)),
        status     TEXT NOT NULL CHECK (status IN ('pending', 'running', 'done', 'needs_owner')),
        attempts   INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        last_error TEXT CHECK (last_error IS NULL OR length(last_error) <= 200),
        run_id     TEXT REFERENCES runs (id),
        created_at TEXT NOT NULL,
        not_before TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        done_at    TEXT,
        UNIQUE (source, source_id),
        CHECK (status IS NOT 'running' OR run_id IS NOT NULL),
        CHECK ((status IN ('done', 'needs_owner')) = (done_at IS NOT NULL))
    ) STRICT;
    INSERT INTO new_events SELECT id, source, source_id, kind, payload, status, attempts,
        last_error, run_id, created_at, not_before, updated_at, done_at FROM events ORDER BY id;
    """
    + _keep_sequence("events")
    + """
    DROP TABLE events;
    ALTER TABLE new_events RENAME TO events;
    CREATE INDEX events_status ON events (status, not_before);

    CREATE TABLE new_reported (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        what        TEXT NOT NULL CHECK (what IN ('email_needs_owner', 'event_needs_owner',
                                                  'action_waiting')),
        pointer     TEXT NOT NULL CHECK (length(pointer) BETWEEN 1 AND 200),
        message_id  TEXT NOT NULL DEFAULT '',
        outbox_id   INTEGER NOT NULL REFERENCES outbox (id),
        reported_at TEXT NOT NULL,
        UNIQUE (what, pointer)
    ) STRICT;
    INSERT INTO new_reported SELECT id, what, pointer, message_id, outbox_id, reported_at
        FROM reported ORDER BY id;
    """
    + _keep_sequence("reported")
    + """
    DROP TABLE reported;
    ALTER TABLE new_reported RENAME TO reported;

    CREATE TABLE new_notify_sends (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        channel    TEXT NOT NULL CHECK (channel IN ('discord')),
        status     TEXT NOT NULL CHECK (status IN ('sending', 'retry', 'sent', 'failed',
                                                  'unknown')),
        emails     INTEGER NOT NULL CHECK (emails >= 0),
        jobs       INTEGER NOT NULL CHECK (jobs >= 0),
        actions    INTEGER NOT NULL DEFAULT 0 CHECK (actions >= 0),
        attempts   INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        last_error TEXT CHECK (last_error IS NULL OR length(last_error) <= 200),
        not_before TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        sent_at    TEXT,
        CHECK ((status IS 'sent') = (sent_at IS NOT NULL)),
        CHECK (emails + jobs + actions > 0)
    ) STRICT;
    INSERT INTO new_notify_sends (id, channel, status, emails, jobs, attempts, last_error,
        not_before, created_at, updated_at, sent_at)
        SELECT id, channel, status, emails, jobs, attempts, last_error, not_before, created_at,
               updated_at, sent_at FROM notify_sends ORDER BY id;
    """
    + _keep_sequence("notify_sends")
    + """
    DROP TABLE notify_sends;
    ALTER TABLE new_notify_sends RENAME TO notify_sends;

    CREATE TABLE pending_actions (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        kind        TEXT NOT NULL CHECK (kind IN ('move')),
        account     TEXT NOT NULL,
        folder      TEXT NOT NULL,
        uidvalidity INTEGER NOT NULL,
        uid         INTEGER NOT NULL,
        message_id  TEXT NOT NULL DEFAULT '',
        target      TEXT NOT NULL CHECK (target GLOB 'Hugo/?*' AND target NOT GLOB 'Hugo/*/*'),
        label       TEXT NOT NULL,
        status      TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'executing', 'done',
                                                    'rejected', 'stale', 'expired')),
        decided_by  TEXT CHECK (decided_by IS NULL OR decided_by IS 'owner'),
        reason      TEXT CHECK (reason IS NULL OR length(reason) <= 200),
        run_id      TEXT NOT NULL REFERENCES runs (id),
        event_id    INTEGER REFERENCES events (id),
        created_at  TEXT NOT NULL,
        expires_at  TEXT NOT NULL,
        decided_at  TEXT,
        done_at     TEXT,
        UNIQUE (account, folder, uidvalidity, uid, target),
        CHECK (status NOT IN ('approved', 'executing', 'done', 'rejected')
               OR (decided_by IS 'owner' AND decided_at IS NOT NULL)),
        CHECK (status IS NOT 'done' OR done_at IS NOT NULL)
    ) STRICT;
    CREATE INDEX pending_actions_status ON pending_actions (status);
    """
)

# 10: see _MIGRATIONS. Rebuilt tables keep every row, id, and AUTOINCREMENT counter.
_REACTIONS_MIGRATION = (
    """
    CREATE TABLE new_events (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        source     TEXT NOT NULL CHECK (source IN ('timer', 'mail', 'owner', 'discord')),
        source_id  TEXT NOT NULL CHECK (length(source_id) BETWEEN 1 AND 200),
        kind       TEXT NOT NULL CHECK (kind IN ('triage_nightly', 'new_mail',
                                                 'action_approved', 'discord_reaction')),
        payload    TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload)),
        status     TEXT NOT NULL CHECK (status IN ('pending', 'running', 'done', 'needs_owner')),
        attempts   INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        last_error TEXT CHECK (last_error IS NULL OR length(last_error) <= 200),
        run_id     TEXT REFERENCES runs (id),
        created_at TEXT NOT NULL,
        not_before TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        done_at    TEXT,
        UNIQUE (source, source_id),
        CHECK (status IS NOT 'running' OR run_id IS NOT NULL),
        CHECK ((status IN ('done', 'needs_owner')) = (done_at IS NOT NULL))
    ) STRICT;
    INSERT INTO new_events SELECT id, source, source_id, kind, payload, status, attempts,
        last_error, run_id, created_at, not_before, updated_at, done_at FROM events ORDER BY id;
    """
    + _keep_sequence("events")
    + """
    DROP TABLE events;
    ALTER TABLE new_events RENAME TO events;
    CREATE INDEX events_status ON events (status, not_before);

    CREATE TABLE new_notify_items (
        outbox_id INTEGER NOT NULL REFERENCES outbox (id),
        send_id   INTEGER NOT NULL REFERENCES notify_sends (id),
        PRIMARY KEY (outbox_id, send_id)
    ) STRICT;
    INSERT INTO new_notify_items SELECT outbox_id, send_id FROM notify_items;
    DROP TABLE notify_items;
    ALTER TABLE new_notify_items RENAME TO notify_items;
    CREATE INDEX notify_items_send ON notify_items (send_id);

    ALTER TABLE notify_sends ADD COLUMN kind TEXT NOT NULL DEFAULT 'nudge'
        CHECK (kind IN ('nudge', 'reminder'));
    ALTER TABLE notify_sends ADD COLUMN discord_channel TEXT
        CHECK (discord_channel IS NULL OR discord_channel GLOB '[1-9][0-9]*');
    ALTER TABLE notify_sends ADD COLUMN discord_message TEXT
        CHECK (discord_message IS NULL OR discord_message GLOB '[1-9][0-9]*');
    ALTER TABLE notify_sends ADD COLUMN reactions_added INTEGER NOT NULL DEFAULT 0
        CHECK (reactions_added IN (0, 1));

    ALTER TABLE outbox ADD COLUMN acked_at TEXT;
    ALTER TABLE outbox ADD COLUMN remind_at TEXT;
    CREATE INDEX outbox_remind ON outbox (remind_at);

    CREATE TABLE discord_reactions (
        send_id     INTEGER NOT NULL REFERENCES notify_sends (id),
        reaction    TEXT NOT NULL CHECK (reaction IN ('ack', 'snooze')),
        present     INTEGER NOT NULL CHECK (present IN (0, 1)),
        appeared    INTEGER NOT NULL CHECK (appeared >= 1),
        first_seen  TEXT NOT NULL,
        changed_at  TEXT NOT NULL,
        PRIMARY KEY (send_id, reaction)
    ) STRICT;
    """
)

# 12: see _MIGRATIONS. Rebuilt tables keep every row, id, and AUTOINCREMENT counter.
_FOLLOWUP_MIGRATION = (
    """
    CREATE TABLE new_events (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        source     TEXT NOT NULL CHECK (source IN ('timer', 'mail', 'owner', 'discord')),
        source_id  TEXT NOT NULL CHECK (length(source_id) BETWEEN 1 AND 200),
        kind       TEXT NOT NULL CHECK (kind IN ('triage_nightly', 'new_mail',
                                                 'action_approved', 'discord_reaction',
                                                 'application_followup')),
        payload    TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload)),
        status     TEXT NOT NULL CHECK (status IN ('pending', 'running', 'done', 'needs_owner')),
        attempts   INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        last_error TEXT CHECK (last_error IS NULL OR length(last_error) <= 200),
        run_id     TEXT REFERENCES runs (id),
        created_at TEXT NOT NULL,
        not_before TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        done_at    TEXT,
        UNIQUE (source, source_id),
        CHECK (status IS NOT 'running' OR run_id IS NOT NULL),
        CHECK ((status IN ('done', 'needs_owner')) = (done_at IS NOT NULL))
    ) STRICT;
    INSERT INTO new_events SELECT id, source, source_id, kind, payload, status, attempts,
        last_error, run_id, created_at, not_before, updated_at, done_at FROM events ORDER BY id;
    """
    + _keep_sequence("events")
    + """
    DROP TABLE events;
    ALTER TABLE new_events RENAME TO events;
    CREATE INDEX events_status ON events (status, not_before);

    CREATE TABLE new_timers (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        name       TEXT NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 80),
        kind       TEXT NOT NULL CHECK (kind IN ('schedule', 'followup')),
        action     TEXT NOT NULL CHECK (action IN ('triage_nightly', 'mail_poll',
                                                   'application_followup')),
        recurrence TEXT CHECK (recurrence IS NULL OR json_valid(recurrence)),
        next_due   TEXT,
        last_fired TEXT,
        status     TEXT NOT NULL CHECK (status IN ('active', 'done')),
        state      TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(state)),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        CHECK ((kind IS 'schedule') = (recurrence IS NOT NULL)),
        CHECK (status IS NOT 'active' OR next_due IS NOT NULL)
    ) STRICT;
    INSERT INTO new_timers SELECT id, name, kind, action, recurrence, next_due, last_fired,
        status, state, created_at, updated_at FROM timers ORDER BY id;
    """
    + _keep_sequence("timers")
    + """
    DROP TABLE timers;
    ALTER TABLE new_timers RENAME TO timers;

    CREATE TABLE new_reported (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        what        TEXT NOT NULL CHECK (what IN ('email_needs_owner', 'event_needs_owner',
                                                  'action_waiting', 'application_quiet')),
        pointer     TEXT NOT NULL CHECK (length(pointer) BETWEEN 1 AND 200),
        message_id  TEXT NOT NULL DEFAULT '',
        outbox_id   INTEGER NOT NULL REFERENCES outbox (id),
        reported_at TEXT NOT NULL,
        UNIQUE (what, pointer)
    ) STRICT;
    INSERT INTO new_reported SELECT id, what, pointer, message_id, outbox_id, reported_at
        FROM reported ORDER BY id;
    """
    + _keep_sequence("reported")
    + """
    DROP TABLE reported;
    ALTER TABLE new_reported RENAME TO reported;

    CREATE TABLE new_notify_sends (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        channel         TEXT NOT NULL CHECK (channel IN ('discord')),
        status          TEXT NOT NULL CHECK (status IN ('sending', 'retry', 'sent', 'failed',
                                                       'unknown')),
        emails          INTEGER NOT NULL CHECK (emails >= 0),
        jobs            INTEGER NOT NULL CHECK (jobs >= 0),
        actions         INTEGER NOT NULL DEFAULT 0 CHECK (actions >= 0),
        followups       INTEGER NOT NULL DEFAULT 0 CHECK (followups >= 0),
        attempts        INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        last_error      TEXT CHECK (last_error IS NULL OR length(last_error) <= 200),
        not_before      TEXT NOT NULL,
        created_at      TEXT NOT NULL,
        updated_at      TEXT NOT NULL,
        sent_at         TEXT,
        kind            TEXT NOT NULL DEFAULT 'nudge' CHECK (kind IN ('nudge', 'reminder')),
        discord_channel TEXT CHECK (discord_channel IS NULL OR discord_channel GLOB '[1-9][0-9]*'),
        discord_message TEXT CHECK (discord_message IS NULL OR discord_message GLOB '[1-9][0-9]*'),
        reactions_added INTEGER NOT NULL DEFAULT 0 CHECK (reactions_added IN (0, 1)),
        CHECK ((status IS 'sent') = (sent_at IS NOT NULL)),
        CHECK (emails + jobs + actions + followups > 0)
    ) STRICT;
    INSERT INTO new_notify_sends (id, channel, status, emails, jobs, actions, attempts,
        last_error, not_before, created_at, updated_at, sent_at, kind, discord_channel,
        discord_message, reactions_added)
        SELECT id, channel, status, emails, jobs, actions, attempts, last_error, not_before,
               created_at, updated_at, sent_at, kind, discord_channel, discord_message,
               reactions_added FROM notify_sends ORDER BY id;
    """
    + _keep_sequence("notify_sends")
    + """
    DROP TABLE notify_sends;
    ALTER TABLE new_notify_sends RENAME TO notify_sends;
    """
)


# A date as YYYY-MM-DD, checked by shape here and by value in code.
_DAY = "GLOB '[12][0-9][0-9][0-9]-[01][0-9]-[0-3][0-9]'"
# A ticker as Yahoo writes it: capitals, digits, a dot or a dash, such as VTI or BRK-B.
_TICKER = "BETWEEN 1 AND 10 AND {0} GLOB '[A-Z]*' AND {0} NOT GLOB '*[^A-Z0-9.-]*'"

_MONEY_MIGRATION = f"""
    CREATE TABLE money_accounts (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        name       TEXT NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 40
                                               AND name NOT GLOB '*[0-9][0-9][0-9][0-9]*'),
        kind       TEXT NOT NULL CHECK (kind IN ('brokerage', 'roth_ira', 'cash')),
        run_id     TEXT NOT NULL REFERENCES runs (id),
        created_at TEXT NOT NULL
    ) STRICT;

    CREATE TABLE money_lots (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id     INTEGER NOT NULL REFERENCES money_accounts (id),
        ticker         TEXT NOT NULL CHECK (length(ticker) {_TICKER.format("ticker")}),
        shares         REAL NOT NULL CHECK (shares > 0),
        cost_per_share REAL NOT NULL CHECK (cost_per_share >= 0),
        bought_on      TEXT NOT NULL CHECK (bought_on {_DAY}),
        run_id         TEXT NOT NULL REFERENCES runs (id),
        created_at     TEXT NOT NULL
    ) STRICT;
    CREATE INDEX money_lots_account ON money_lots (account_id);

    CREATE TABLE money_sales (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        lot_id     INTEGER NOT NULL REFERENCES money_lots (id),
        shares     REAL NOT NULL CHECK (shares > 0),
        price      REAL NOT NULL CHECK (price >= 0),
        sold_on    TEXT NOT NULL CHECK (sold_on {_DAY}),
        run_id     TEXT NOT NULL REFERENCES runs (id),
        created_at TEXT NOT NULL
    ) STRICT;
    CREATE INDEX money_sales_lot ON money_sales (lot_id);

    CREATE TABLE money_cash (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL REFERENCES money_accounts (id),
        amount     REAL NOT NULL CHECK (amount >= 0),
        as_of      TEXT NOT NULL CHECK (as_of {_DAY}),
        run_id     TEXT NOT NULL REFERENCES runs (id),
        created_at TEXT NOT NULL
    ) STRICT;
    CREATE INDEX money_cash_account ON money_cash (account_id, as_of);

    CREATE TABLE money_prices (
        ticker     TEXT NOT NULL CHECK (length(ticker) {_TICKER.format("ticker")}),
        day        TEXT NOT NULL CHECK (day {_DAY}),
        close      REAL NOT NULL CHECK (close > 0),
        adj_close  REAL NOT NULL CHECK (adj_close > 0),
        fetched_at TEXT NOT NULL,
        PRIMARY KEY (ticker, day)
    ) STRICT, WITHOUT ROWID;

    CREATE TABLE money_quotes (
        ticker         TEXT PRIMARY KEY CHECK (length(ticker) {_TICKER.format("ticker")}),
        quote_type     TEXT NOT NULL CHECK (length(quote_type) <= 20),
        name           TEXT NOT NULL DEFAULT '' CHECK (length(name) <= 120),
        market_cap     REAL,
        pe             REAL,
        dividend_yield REAL,
        expense_ratio  REAL,
        high_52w       REAL,
        fetched_at     TEXT NOT NULL
    ) STRICT;

    CREATE TABLE money_fetches (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id     TEXT NOT NULL REFERENCES runs (id),
        what       TEXT NOT NULL CHECK (what IN ('prices', 'quotes', 'news')),
        status     TEXT NOT NULL CHECK (status IN ('ok', 'failed')),
        tickers    INTEGER NOT NULL DEFAULT 0 CHECK (tickers >= 0),
        last_day   TEXT CHECK (last_day IS NULL OR last_day {_DAY}),
        error      TEXT CHECK (error IS NULL OR length(error) <= 200),
        at         TEXT NOT NULL
    ) STRICT;

    CREATE TABLE money_values (
        day      TEXT NOT NULL CHECK (day {_DAY}),
        scope    TEXT NOT NULL CHECK (scope IS 'total' OR scope GLOB 'account:[1-9]*'),
        value    REAL NOT NULL CHECK (value >= 0),
        cost     REAL NOT NULL CHECK (cost >= 0),
        drawdown REAL NOT NULL CHECK (drawdown <= 0),
        run_id   TEXT NOT NULL REFERENCES runs (id),
        PRIMARY KEY (day, scope)
    ) STRICT, WITHOUT ROWID;

    CREATE TABLE money_metrics (
        day    TEXT NOT NULL CHECK (day {_DAY}),
        scope  TEXT NOT NULL CHECK (scope IS 'total' OR scope GLOB 'account:[1-9]*'
                                    OR scope GLOB 'pair:*'),
        name   TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 40),
        value  REAL NOT NULL,
        run_id TEXT NOT NULL REFERENCES runs (id),
        PRIMARY KEY (day, scope, name)
    ) STRICT, WITHOUT ROWID;

    CREATE TABLE money_matches (
        day       TEXT NOT NULL CHECK (day {_DAY}),
        rule      TEXT NOT NULL CHECK (rule IN ('cheap_fund', 'diversifier', 'quality_on_sale',
                                                'steady_dividend', 'concentration', 'overlap')),
        ticker    TEXT NOT NULL CHECK (length(ticker) BETWEEN 1 AND 40),
        facts     TEXT NOT NULL CHECK (json_valid(facts) AND length(facts) <= 1000),
        reason    TEXT CHECK (reason IS NULL OR length(reason) BETWEEN 1 AND 200),
        run_id    TEXT NOT NULL REFERENCES runs (id),
        PRIMARY KEY (day, rule, ticker)
    ) STRICT, WITHOUT ROWID;

    CREATE TABLE money_headlines (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        link         TEXT NOT NULL UNIQUE CHECK (length(link) BETWEEN 8 AND 500
                                                 AND (link GLOB 'https://*'
                                                      OR link GLOB 'http://*')),
        title        TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 300),
        source       TEXT NOT NULL CHECK (length(source) BETWEEN 1 AND 60),
        feed         TEXT NOT NULL CHECK (feed IS 'market' OR length(feed) BETWEEN 1 AND 10),
        published_at TEXT,
        fetched_at   TEXT NOT NULL,
        about        TEXT CHECK (about IS NULL OR length(about) BETWEEN 1 AND 10),
        matters      INTEGER CHECK (matters IS NULL OR matters IN (0, 1)),
        run_id       TEXT NOT NULL REFERENCES runs (id),
        CHECK ((about IS NULL) = (matters IS NULL))
    ) STRICT;
    CREATE INDEX money_headlines_time ON money_headlines (published_at);

    CREATE TABLE money_briefs (
        day          TEXT PRIMARY KEY CHECK (day {_DAY}),
        run_id       TEXT NOT NULL REFERENCES runs (id),
        created_at   TEXT NOT NULL
    ) STRICT;
"""

_MONEY_RUNTIME_MIGRATION = (
    """
    CREATE TABLE new_events (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        source     TEXT NOT NULL CHECK (source IN ('timer', 'mail', 'owner', 'discord')),
        source_id  TEXT NOT NULL CHECK (length(source_id) BETWEEN 1 AND 200),
        kind       TEXT NOT NULL CHECK (kind IN ('triage_nightly', 'new_mail',
                                                 'action_approved', 'discord_reaction',
                                                 'application_followup', 'money_daily',
                                                 'money_brief')),
        payload    TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload)),
        status     TEXT NOT NULL CHECK (status IN ('pending', 'running', 'done', 'needs_owner')),
        attempts   INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        last_error TEXT CHECK (last_error IS NULL OR length(last_error) <= 200),
        run_id     TEXT REFERENCES runs (id),
        created_at TEXT NOT NULL,
        not_before TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        done_at    TEXT,
        UNIQUE (source, source_id),
        CHECK (status IS NOT 'running' OR run_id IS NOT NULL),
        CHECK ((status IN ('done', 'needs_owner')) = (done_at IS NOT NULL))
    ) STRICT;
    INSERT INTO new_events SELECT id, source, source_id, kind, payload, status, attempts,
        last_error, run_id, created_at, not_before, updated_at, done_at FROM events ORDER BY id;
    """
    + _keep_sequence("events")
    + """
    DROP TABLE events;
    ALTER TABLE new_events RENAME TO events;
    CREATE INDEX events_status ON events (status, not_before);

    CREATE TABLE new_timers (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        name       TEXT NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 80),
        kind       TEXT NOT NULL CHECK (kind IN ('schedule', 'followup')),
        action     TEXT NOT NULL CHECK (action IN ('triage_nightly', 'mail_poll',
                                                   'application_followup', 'money_daily',
                                                   'money_brief')),
        recurrence TEXT CHECK (recurrence IS NULL OR json_valid(recurrence)),
        next_due   TEXT,
        last_fired TEXT,
        status     TEXT NOT NULL CHECK (status IN ('active', 'done')),
        state      TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(state)),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        CHECK ((kind IS 'schedule') = (recurrence IS NOT NULL)),
        CHECK (status IS NOT 'active' OR next_due IS NOT NULL)
    ) STRICT;
    INSERT INTO new_timers SELECT id, name, kind, action, recurrence, next_due, last_fired,
        status, state, created_at, updated_at FROM timers ORDER BY id;
    """
    + _keep_sequence("timers")
    + """
    DROP TABLE timers;
    ALTER TABLE new_timers RENAME TO timers;

    CREATE TABLE new_reported (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        what        TEXT NOT NULL CHECK (what IN ('email_needs_owner', 'event_needs_owner',
                                                  'action_waiting', 'application_quiet',
                                                  'money_brief')),
        pointer     TEXT NOT NULL CHECK (length(pointer) BETWEEN 1 AND 200),
        message_id  TEXT NOT NULL DEFAULT '',
        outbox_id   INTEGER NOT NULL REFERENCES outbox (id),
        reported_at TEXT NOT NULL,
        UNIQUE (what, pointer)
    ) STRICT;
    INSERT INTO new_reported SELECT id, what, pointer, message_id, outbox_id, reported_at
        FROM reported ORDER BY id;
    """
    + _keep_sequence("reported")
    + """
    DROP TABLE reported;
    ALTER TABLE new_reported RENAME TO reported;

    CREATE TABLE new_notify_sends (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        channel         TEXT NOT NULL CHECK (channel IN ('discord')),
        status          TEXT NOT NULL CHECK (status IN ('sending', 'retry', 'sent', 'failed',
                                                       'unknown')),
        emails          INTEGER NOT NULL CHECK (emails >= 0),
        jobs            INTEGER NOT NULL CHECK (jobs >= 0),
        actions         INTEGER NOT NULL DEFAULT 0 CHECK (actions >= 0),
        followups       INTEGER NOT NULL DEFAULT 0 CHECK (followups >= 0),
        attempts        INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        last_error      TEXT CHECK (last_error IS NULL OR length(last_error) <= 200),
        not_before      TEXT NOT NULL,
        created_at      TEXT NOT NULL,
        updated_at      TEXT NOT NULL,
        sent_at         TEXT,
        kind            TEXT NOT NULL DEFAULT 'nudge' CHECK (kind IN ('nudge', 'reminder')),
        discord_channel TEXT CHECK (discord_channel IS NULL OR discord_channel GLOB '[1-9][0-9]*'),
        discord_message TEXT CHECK (discord_message IS NULL OR discord_message GLOB '[1-9][0-9]*'),
        reactions_added INTEGER NOT NULL DEFAULT 0 CHECK (reactions_added IN (0, 1)),
        briefs          INTEGER NOT NULL DEFAULT 0 CHECK (briefs IN (0, 1)),
        CHECK ((status IS 'sent') = (sent_at IS NOT NULL)),
        CHECK (emails + jobs + actions + followups + briefs > 0)
    ) STRICT;
    INSERT INTO new_notify_sends (id, channel, status, emails, jobs, actions, followups,
        attempts, last_error, not_before, created_at, updated_at, sent_at, kind,
        discord_channel, discord_message, reactions_added)
        SELECT id, channel, status, emails, jobs, actions, followups, attempts, last_error,
               not_before, created_at, updated_at, sent_at, kind, discord_channel,
               discord_message, reactions_added FROM notify_sends ORDER BY id;
    """
    + _keep_sequence("notify_sends")
    + """
    DROP TABLE notify_sends;
    ALTER TABLE new_notify_sends RENAME TO notify_sends;
    """
)

_SCREENS_MIGRATION = (
    """
    CREATE TABLE new_events (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        source     TEXT NOT NULL CHECK (source IN ('timer', 'mail', 'owner', 'discord')),
        source_id  TEXT NOT NULL CHECK (length(source_id) BETWEEN 1 AND 200),
        kind       TEXT NOT NULL CHECK (kind IN ('triage_nightly', 'new_mail',
                                                 'action_approved', 'discord_reaction',
                                                 'application_followup', 'money_daily',
                                                 'money_brief', 'ask_question')),
        payload    TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload)),
        status     TEXT NOT NULL CHECK (status IN ('pending', 'running', 'done', 'needs_owner')),
        attempts   INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        last_error TEXT CHECK (last_error IS NULL OR length(last_error) <= 200),
        run_id     TEXT REFERENCES runs (id),
        created_at TEXT NOT NULL,
        not_before TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        done_at    TEXT,
        UNIQUE (source, source_id),
        CHECK (status IS NOT 'running' OR run_id IS NOT NULL),
        CHECK ((status IN ('done', 'needs_owner')) = (done_at IS NOT NULL))
    ) STRICT;
    INSERT INTO new_events SELECT id, source, source_id, kind, payload, status, attempts,
        last_error, run_id, created_at, not_before, updated_at, done_at FROM events ORDER BY id;
    """
    + _keep_sequence("events")
    + """
    DROP TABLE events;
    ALTER TABLE new_events RENAME TO events;
    CREATE INDEX events_status ON events (status, not_before);

    CREATE TABLE questions (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        text        TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 200),
        status      TEXT NOT NULL CHECK (status IN ('pending', 'answered', 'refused')),
        refusal     TEXT CHECK (refusal IS NULL OR refusal IN ('action', 'no_data', 'unclear',
                                                               'invalid_plan')),
        plan        TEXT CHECK (plan IS NULL OR json_valid(plan)),
        answer      TEXT CHECK (answer IS NULL OR json_valid(answer)),
        summary     TEXT CHECK (summary IS NULL OR length(summary) <= 300),
        event_id    INTEGER REFERENCES events (id),
        run_id      TEXT REFERENCES runs (id),
        created_at  TEXT NOT NULL,
        answered_at TEXT,
        CHECK ((status IS 'pending') = (answered_at IS NULL)),
        CHECK ((status IS 'answered') = (answer IS NOT NULL)),
        CHECK ((status IS 'refused') = (refusal IS NOT NULL)),
        CHECK (summary IS NULL OR status IS 'answered')
    ) STRICT;
    """
)


_MONEY_ENTRIES_MIGRATION = f"""
    CREATE TABLE money_apy (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL REFERENCES money_accounts (id),
        apy        REAL NOT NULL CHECK (apy >= 0 AND apy <= 0.25),
        as_of      TEXT NOT NULL CHECK (as_of {_DAY}),
        run_id     TEXT NOT NULL REFERENCES runs (id),
        created_at TEXT NOT NULL
    ) STRICT;
    CREATE INDEX money_apy_account ON money_apy (account_id, as_of);

    CREATE TABLE money_contributions (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL REFERENCES money_accounts (id),
        amount     REAL NOT NULL CHECK (amount > 0 AND amount <= 100000),
        made_on    TEXT NOT NULL CHECK (made_on {_DAY}),
        tax_year   INTEGER NOT NULL CHECK (tax_year BETWEEN 1998 AND 2200),
        run_id     TEXT NOT NULL REFERENCES runs (id),
        created_at TEXT NOT NULL
    ) STRICT;
    CREATE INDEX money_contributions_year ON money_contributions (tax_year, account_id);
"""

_NOTES_MIGRATION = (
    """
    CREATE TABLE new_events (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        source     TEXT NOT NULL CHECK (source IN ('timer', 'mail', 'owner', 'discord')),
        source_id  TEXT NOT NULL CHECK (length(source_id) BETWEEN 1 AND 200),
        kind       TEXT NOT NULL CHECK (kind IN ('triage_nightly', 'new_mail',
                                                 'action_approved', 'discord_reaction',
                                                 'application_followup', 'money_daily',
                                                 'money_brief', 'ask_question',
                                                 'notes_nightly', 'point_screen')),
        payload    TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload)),
        status     TEXT NOT NULL CHECK (status IN ('pending', 'running', 'done', 'needs_owner')),
        attempts   INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        last_error TEXT CHECK (last_error IS NULL OR length(last_error) <= 200),
        run_id     TEXT REFERENCES runs (id),
        created_at TEXT NOT NULL,
        not_before TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        done_at    TEXT,
        UNIQUE (source, source_id),
        CHECK (status IS NOT 'running' OR run_id IS NOT NULL),
        CHECK ((status IN ('done', 'needs_owner')) = (done_at IS NOT NULL))
    ) STRICT;
    INSERT INTO new_events SELECT id, source, source_id, kind, payload, status, attempts,
        last_error, run_id, created_at, not_before, updated_at, done_at FROM events ORDER BY id;
    """
    + _keep_sequence("events")
    + """
    DROP TABLE events;
    ALTER TABLE new_events RENAME TO events;
    CREATE INDEX events_status ON events (status, not_before);

    CREATE TABLE new_timers (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        name       TEXT NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 80),
        kind       TEXT NOT NULL CHECK (kind IN ('schedule', 'followup')),
        action     TEXT NOT NULL CHECK (action IN ('triage_nightly', 'mail_poll',
                                                   'application_followup', 'money_daily',
                                                   'money_brief', 'notes_nightly')),
        recurrence TEXT CHECK (recurrence IS NULL OR json_valid(recurrence)),
        next_due   TEXT,
        last_fired TEXT,
        status     TEXT NOT NULL CHECK (status IN ('active', 'done')),
        state      TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(state)),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        CHECK ((kind IS 'schedule') = (recurrence IS NOT NULL)),
        CHECK (status IS NOT 'active' OR next_due IS NOT NULL)
    ) STRICT;
    INSERT INTO new_timers SELECT id, name, kind, action, recurrence, next_due, last_fired,
        status, state, created_at, updated_at FROM timers ORDER BY id;
    """
    + _keep_sequence("timers")
    + """
    DROP TABLE timers;
    ALTER TABLE new_timers RENAME TO timers;

    CREATE TABLE notes (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        kind       TEXT NOT NULL CHECK (kind IN ('person', 'project', 'plan')),
        title      TEXT NOT NULL COLLATE NOCASE UNIQUE CHECK (length(title) BETWEEN 1 AND 80),
        created_at TEXT NOT NULL
    ) STRICT;

    CREATE TABLE note_lines (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        note_id    INTEGER NOT NULL REFERENCES notes (id),
        text       TEXT NOT NULL CHECK (length(text) <= 300),
        detail     TEXT NOT NULL DEFAULT '' CHECK (length(detail) <= 200),
        source     TEXT NOT NULL CHECK (source IN ('owner', 'email', 'application')),
        source_ref TEXT CHECK (source_ref IS NULL OR length(source_ref) BETWEEN 1 AND 200),
        status     TEXT NOT NULL CHECK (status IN ('proposed', 'kept')),
        edited     INTEGER NOT NULL DEFAULT 0 CHECK (edited IN (0, 1)),
        said_at    TEXT NOT NULL,
        run_id     TEXT NOT NULL REFERENCES runs (id),
        decided_at TEXT,
        CHECK (text <> '' OR detail <> ''),
        CHECK ((source IS 'owner') = (source_ref IS NULL)),
        CHECK (source IS NOT 'owner' OR status IS 'kept'),
        CHECK ((status IS 'kept') = (decided_at IS NOT NULL))
    ) STRICT;
    CREATE INDEX note_lines_note ON note_lines (note_id, status);

    CREATE TABLE note_sources (
        ref    TEXT PRIMARY KEY CHECK (length(ref) BETWEEN 1 AND 200),
        run_id TEXT NOT NULL REFERENCES runs (id)
    ) STRICT, WITHOUT ROWID;

    CREATE TABLE points (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        goal       TEXT NOT NULL CHECK (length(goal) BETWEEN 1 AND 200),
        status     TEXT NOT NULL CHECK (status IN ('pending', 'shown', 'not_there', 'blocked',
                                                   'failed')),
        created_at TEXT NOT NULL,
        done_at    TEXT,
        CHECK ((status IS 'pending') = (done_at IS NULL))
    ) STRICT;
    """
)

_TASKS_MIGRATION = (
    """
    CREATE TABLE new_events (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        source     TEXT NOT NULL CHECK (source IN ('timer', 'mail', 'owner', 'discord')),
        source_id  TEXT NOT NULL CHECK (length(source_id) BETWEEN 1 AND 200),
        kind       TEXT NOT NULL CHECK (kind IN ('triage_nightly', 'new_mail',
                                                 'action_approved', 'discord_reaction',
                                                 'application_followup', 'money_daily',
                                                 'money_brief', 'ask_question',
                                                 'notes_nightly', 'point_screen',
                                                 'do_task')),
        payload    TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload)),
        status     TEXT NOT NULL CHECK (status IN ('pending', 'running', 'done', 'needs_owner')),
        attempts   INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        last_error TEXT CHECK (last_error IS NULL OR length(last_error) <= 200),
        run_id     TEXT REFERENCES runs (id),
        created_at TEXT NOT NULL,
        not_before TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        done_at    TEXT,
        UNIQUE (source, source_id),
        CHECK (status IS NOT 'running' OR run_id IS NOT NULL),
        CHECK ((status IN ('done', 'needs_owner')) = (done_at IS NOT NULL))
    ) STRICT;
    INSERT INTO new_events SELECT id, source, source_id, kind, payload, status, attempts,
        last_error, run_id, created_at, not_before, updated_at, done_at FROM events ORDER BY id;
    """
    + _keep_sequence("events")
    + """
    DROP TABLE events;
    ALTER TABLE new_events RENAME TO events;
    CREATE INDEX events_status ON events (status, not_before);

    CREATE TABLE tasks (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        goal       TEXT NOT NULL CHECK (length(goal) BETWEEN 1 AND 500),
        status     TEXT NOT NULL CHECK (status IN ('pending', 'working', 'asking', 'finished',
                                                   'stuck', 'blocked', 'stopped', 'failed')),
        doing      TEXT CHECK (doing IS NULL OR length(doing) BETWEEN 1 AND 300),
        answer     TEXT CHECK (answer IS NULL OR answer IN ('yes', 'no')),
        stop       INTEGER NOT NULL DEFAULT 0 CHECK (stop IN (0, 1)),
        steps      INTEGER NOT NULL DEFAULT 0 CHECK (steps >= 0),
        created_at TEXT NOT NULL,
        done_at    TEXT,
        CHECK ((status IN ('pending', 'working', 'asking')) = (done_at IS NULL)),
        CHECK (status IS NOT 'asking' OR doing IS NOT NULL),
        CHECK (answer IS NULL OR status IS 'asking'),
        CHECK (done_at IS NULL OR doing IS NULL)
    ) STRICT;
    CREATE UNIQUE INDEX tasks_one_open ON tasks ((1))
        WHERE status IN ('pending', 'working', 'asking');
    """
)

_CAREEROPS_MIGRATION = (
    """
    CREATE TABLE new_applications (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        company       TEXT NOT NULL CHECK (length(company) BETWEEN 1 AND 100),
        role          TEXT NOT NULL DEFAULT '' CHECK (length(role) <= 120),
        stage         TEXT NOT NULL CHECK (stage IN ('lead', 'applied', 'screening',
                                                     'interviewing',
                                                     'offer', 'rejected', 'withdrawn',
                                                     'closed')),
        source        TEXT NOT NULL CHECK (source IN ('mail', 'owner', 'careerops')),
        first_seen    TEXT NOT NULL,
        last_activity TEXT NOT NULL,
        next_step_due TEXT CHECK (next_step_due IS NULL OR date(next_step_due) IS next_step_due),
        notes         TEXT NOT NULL DEFAULT '' CHECK (length(notes) <= 500),
        owner_set     TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(owner_set)),
        merged_into   INTEGER REFERENCES applications (id),
        run_id        TEXT NOT NULL REFERENCES runs (id),
        updated_at    TEXT NOT NULL,
        CHECK (merged_into IS NULL OR merged_into IS NOT id)
    ) STRICT;
    INSERT INTO new_applications SELECT id, company, role, stage, source, first_seen,
        last_activity, next_step_due, notes, owner_set, merged_into, run_id, updated_at
        FROM applications ORDER BY id;
    """
    + _keep_sequence("applications")
    + """
    DROP TABLE applications;
    ALTER TABLE new_applications RENAME TO applications;
    CREATE INDEX applications_stage ON applications (stage);
    """
)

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
    _ROLE_MIGRATION,
    # 5: the owner's profile, one row at most. It lives here, in data/, never in the repo.
    """
    CREATE TABLE owner (
        id           INTEGER PRIMARY KEY CHECK (id IS 1),
        display_name TEXT CHECK (display_name IS NULL OR length(display_name) BETWEEN 1 AND 60),
        mail_address TEXT CHECK (mail_address IS NULL OR length(mail_address) BETWEEN 3 AND 254),
        updated_at   TEXT NOT NULL,
        run_id       TEXT NOT NULL REFERENCES runs (id)
    ) STRICT;
    """,
    # 6: learning from the owner's corrections (Stage 5). The ledger keeps each email's subject,
    # for `hugo review`, whether it was found in the spam folder, and whether the receiving
    # server saw SPF or DKIM pass for the sender's domain, which a rule needs before it may keep
    # mail out of spam. A correction names the right label, or for a move only the label that
    # was wrong. Lessons keep the corrections behind them, and a replay records the eval and
    # gate a lesson passed for one skill version.
    """
    ALTER TABLE messages ADD COLUMN subject TEXT NOT NULL DEFAULT '';
    ALTER TABLE messages ADD COLUMN authenticated INTEGER
        CHECK (authenticated IS NULL OR authenticated IN (0, 1));
    ALTER TABLE messages ADD COLUMN in_spam INTEGER CHECK (in_spam IS NULL OR in_spam IN (0, 1));

    CREATE TABLE corrections (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        at            TEXT NOT NULL,
        run_id        TEXT NOT NULL REFERENCES runs (id),
        triage_run_id TEXT NOT NULL REFERENCES runs (id),
        log_id        INTEGER NOT NULL REFERENCES raw_log (id),
        source        TEXT NOT NULL CHECK (source IN ('owner', 'detected')),
        sender        TEXT NOT NULL,
        message_id    TEXT NOT NULL DEFAULT '',
        folder        TEXT NOT NULL,
        uidvalidity   INTEGER NOT NULL,
        uid           INTEGER NOT NULL,
        hugo_label    TEXT,
        label         TEXT,
        not_label     TEXT,
        topic         TEXT,
        CHECK ((label IS NULL) != (not_label IS NULL)),
        CHECK (label IS NULL OR label IS NOT hugo_label),
        CHECK (topic IS NULL OR label IS 'important')
    ) STRICT;
    CREATE INDEX corrections_sender ON corrections (sender);
    CREATE INDEX corrections_message ON corrections (message_id);

    CREATE TABLE lesson_corrections (
        lesson_id     INTEGER NOT NULL REFERENCES lessons (id),
        correction_id INTEGER NOT NULL REFERENCES corrections (id),
        PRIMARY KEY (lesson_id, correction_id)
    ) STRICT;

    CREATE TABLE lesson_replays (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        lesson_id     INTEGER NOT NULL REFERENCES lessons (id),
        at            TEXT NOT NULL,
        run_id        TEXT NOT NULL REFERENCES runs (id),
        skill         TEXT NOT NULL,
        skill_version INTEGER NOT NULL,
        eval_run      TEXT NOT NULL,
        baseline_run  TEXT NOT NULL,
        gate_passed   INTEGER NOT NULL CHECK (gate_passed IN (0, 1)),
        changed       INTEGER NOT NULL CHECK (changed >= 0),
        uncorrected   INTEGER NOT NULL CHECK (uncorrected >= 0)
    ) STRICT;
    """,
    # 7: the always-on runtime (Stage 6a). Every trigger is an event, deduplicated on its
    # source and source id, and a worker holding the one lease runs pending events in batches.
    # Each attempt claims a new run, recorded in `event_runs`, so a crash is a retry and the
    # retry can see what the earlier attempts already did. Timers hold schedules in UTC and the
    # rule that advances them; the outbox holds finished results, and `reported` what was
    # already shown, by pointer. Payloads are ids and counts only, checked by code.
    """
    CREATE TABLE events (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        source     TEXT NOT NULL CHECK (source IN ('timer', 'mail', 'owner')),
        source_id  TEXT NOT NULL CHECK (length(source_id) BETWEEN 1 AND 200),
        kind       TEXT NOT NULL CHECK (kind IN ('triage_nightly', 'new_mail')),
        payload    TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload)),
        status     TEXT NOT NULL CHECK (status IN ('pending', 'running', 'done', 'needs_owner')),
        attempts   INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        last_error TEXT CHECK (last_error IS NULL OR length(last_error) <= 200),
        run_id     TEXT REFERENCES runs (id),
        created_at TEXT NOT NULL,
        not_before TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        done_at    TEXT,
        UNIQUE (source, source_id),
        CHECK (status IS NOT 'running' OR run_id IS NOT NULL),
        CHECK ((status IN ('done', 'needs_owner')) = (done_at IS NOT NULL))
    ) STRICT;
    CREATE INDEX events_status ON events (status, not_before);

    CREATE TABLE event_runs (
        event_id INTEGER NOT NULL REFERENCES events (id),
        run_id   TEXT NOT NULL REFERENCES runs (id),
        attempt  INTEGER NOT NULL CHECK (attempt >= 1),
        PRIMARY KEY (event_id, run_id),
        UNIQUE (event_id, attempt)
    ) STRICT;

    CREATE TABLE timers (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        name       TEXT NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 80),
        kind       TEXT NOT NULL CHECK (kind IN ('schedule', 'followup')),
        action     TEXT NOT NULL CHECK (action IN ('triage_nightly', 'mail_poll')),
        recurrence TEXT CHECK (recurrence IS NULL OR json_valid(recurrence)),
        next_due   TEXT,
        last_fired TEXT,
        status     TEXT NOT NULL CHECK (status IN ('active', 'done')),
        state      TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(state)),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        CHECK ((kind IS 'schedule') = (recurrence IS NOT NULL)),
        CHECK (status IS NOT 'active' OR next_due IS NOT NULL)
    ) STRICT;

    CREATE TABLE worker_lease (
        id           INTEGER PRIMARY KEY CHECK (id IS 1),
        holder       TEXT NOT NULL CHECK (length(holder) BETWEEN 1 AND 120),
        pid          INTEGER NOT NULL,
        boot_id      TEXT NOT NULL,
        acquired_at  TEXT NOT NULL,
        heartbeat_at TEXT NOT NULL,
        expires_at   TEXT NOT NULL
    ) STRICT;

    CREATE TABLE outbox (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id     TEXT NOT NULL REFERENCES runs (id),
        text       TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 200),
        status     TEXT NOT NULL CHECK (status IN ('pending', 'shown')),
        created_at TEXT NOT NULL,
        shown_at   TEXT,
        CHECK ((status IS 'shown') = (shown_at IS NOT NULL))
    ) STRICT;

    CREATE TABLE reported (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        what        TEXT NOT NULL CHECK (what IN ('email_needs_owner', 'event_needs_owner')),
        pointer     TEXT NOT NULL CHECK (length(pointer) BETWEEN 1 AND 200),
        message_id  TEXT NOT NULL DEFAULT '',
        outbox_id   INTEGER NOT NULL REFERENCES outbox (id),
        reported_at TEXT NOT NULL,
        UNIQUE (what, pointer)
    ) STRICT;
    """,
    # 8: notifications (Stage 6b). A send is one message to the owner's channel, built by code
    # from counts only; `notify_items` ties each outbox entry to the one send that carried it,
    # so nothing is sent twice. A send left `sending` by a crash becomes `unknown`, never resent.
    """
    CREATE TABLE notify_sends (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        channel    TEXT NOT NULL CHECK (channel IN ('discord')),
        status     TEXT NOT NULL CHECK (status IN ('sending', 'retry', 'sent', 'failed',
                                                  'unknown')),
        emails     INTEGER NOT NULL CHECK (emails >= 0),
        jobs       INTEGER NOT NULL CHECK (jobs >= 0),
        attempts   INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        last_error TEXT CHECK (last_error IS NULL OR length(last_error) <= 200),
        not_before TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        sent_at    TEXT,
        CHECK ((status IS 'sent') = (sent_at IS NOT NULL)),
        CHECK (emails + jobs > 0)
    ) STRICT;

    CREATE TABLE notify_items (
        outbox_id INTEGER PRIMARY KEY REFERENCES outbox (id),
        send_id   INTEGER NOT NULL REFERENCES notify_sends (id)
    ) STRICT;
    CREATE INDEX notify_items_send ON notify_items (send_id);
    """,
    # 9: deferred approvals (Stage 6c). A pending action is one mail move Hugo wants and only
    # the owner can approve; the schema refuses an approval by anyone else, and a move only
    # into a folder under Hugo/. Approving makes an event, so `events` takes a new kind, and
    # `reported` and `notify_sends` learn about actions waiting; those three are rebuilt with
    # every row and id kept.
    _APPROVALS_MIGRATION,
    # 10: Discord reactions and reminders (Stage 6d). Nudges come from a bot, which adds its
    # own two reactions; the owner's reactions, seen by polling, become events. Only the
    # owner's acknowledging or snoozing is stored: no name, no text. An outbox entry can now be
    # carried by several sends (its first nudge, then daily reminders), so `notify_items` is
    # rebuilt with a two-column key, and `events` takes a new source and kind.
    _REACTIONS_MIGRATION,
    # 11: job tracking. An application is the owner's job search at one company for one role.
    # `owner_set` maps each field the owner set to when, so a model or code change never
    # overwrites it. An email belongs to at most one application, by Message-ID, with how it
    # was linked and the stage change it caused; `job_mail` records what tracking decided for
    # every email it looked at, so nothing is asked twice and the owner's unlink sticks. Only
    # pointers and short fields are stored, never a body.
    """
    CREATE TABLE applications (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        company       TEXT NOT NULL CHECK (length(company) BETWEEN 1 AND 100),
        role          TEXT NOT NULL DEFAULT '' CHECK (length(role) <= 120),
        stage         TEXT NOT NULL CHECK (stage IN ('applied', 'screening', 'interviewing',
                                                     'offer', 'rejected', 'withdrawn',
                                                     'closed')),
        source        TEXT NOT NULL CHECK (source IN ('mail', 'owner')),
        first_seen    TEXT NOT NULL,
        last_activity TEXT NOT NULL,
        next_step_due TEXT CHECK (next_step_due IS NULL OR date(next_step_due) IS next_step_due),
        notes         TEXT NOT NULL DEFAULT '' CHECK (length(notes) <= 500),
        owner_set     TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(owner_set)),
        merged_into   INTEGER REFERENCES applications (id),
        run_id        TEXT NOT NULL REFERENCES runs (id),
        updated_at    TEXT NOT NULL,
        CHECK (merged_into IS NULL OR merged_into IS NOT id)
    ) STRICT;
    CREATE INDEX applications_stage ON applications (stage);

    CREATE TABLE application_emails (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        application_id INTEGER NOT NULL REFERENCES applications (id),
        message_id     TEXT NOT NULL UNIQUE CHECK (length(message_id) BETWEEN 3 AND 300),
        sender         TEXT NOT NULL DEFAULT '' CHECK (length(sender) <= 254),
        sent_at        TEXT NOT NULL DEFAULT '',
        linked_by      TEXT NOT NULL CHECK (linked_by IN ('thread', 'sender', 'domain', 'model',
                                                          'new', 'owner')),
        stage_before   TEXT,
        stage_after    TEXT,
        stage_by       TEXT CHECK (stage_by IS NULL OR stage_by IN ('model', 'owner')),
        run_id         TEXT NOT NULL REFERENCES runs (id),
        linked_at      TEXT NOT NULL,
        CHECK ((stage_after IS NULL) = (stage_by IS NULL)),
        CHECK (stage_after IS NULL OR stage_after IS NOT stage_before)
    ) STRICT;
    CREATE INDEX application_emails_app ON application_emails (application_id);
    CREATE INDEX application_emails_sender ON application_emails (sender);

    CREATE TABLE job_mail (
        message_id TEXT PRIMARY KEY CHECK (length(message_id) BETWEEN 3 AND 300),
        status     TEXT NOT NULL CHECK (status IN ('linked', 'not_job_related', 'needs_owner',
                                                   'owner_unlinked')),
        decided_by TEXT NOT NULL CHECK (decided_by IN ('code', 'model', 'owner')),
        run_id     TEXT NOT NULL REFERENCES runs (id),
        updated_at TEXT NOT NULL
    ) STRICT;
    """,
    # 12: follow-ups for quiet applications (job tracking on the Stage 6 runtime). A follow-up
    # timer fires an `application_followup` event, whose outbox entry reports the application
    # as quiet, and a nudge counts follow-ups as a fourth fixed sentence. `events`, `timers`,
    # `reported`, and `notify_sends` are rebuilt with every row and id kept.
    _FOLLOWUP_MIGRATION,
    # 13: what the board shows of an email, kept only in this local ledger and never in
    # raw_log: the sender's display name, decoded and stripped of hidden characters, and a
    # short excerpt of its visible text. Rows from before it have no excerpt (NULL), which the
    # board tells apart from an email with no visible text ('').
    """
    ALTER TABLE messages ADD COLUMN sender_name TEXT NOT NULL DEFAULT ''
        CHECK (length(sender_name) <= 100);
    ALTER TABLE messages ADD COLUMN excerpt TEXT CHECK (excerpt IS NULL OR length(excerpt) <= 200);
    """,
    # 14: finance. The owner's accounts, lots, sales and cash, entered by hand and never with
    # an account number (no column holds one, and a name with four digits in a row is
    # refused); daily closes and quotes fetched by `hugo.money.net`; and what the daily job
    # computed: values, metrics, screen matches, headlines, and the morning brief.
    _MONEY_MIGRATION,
    # 15: the finance jobs on the Stage 6 runtime. `events` and `timers` take `money_daily`
    # and `money_brief`, `reported` takes `money_brief`, and a send counts a brief as its own
    # fixed sentence. The four tables are rebuilt with every row and id kept.
    _MONEY_RUNTIME_MIGRATION,
    # 16: screen plans. `events` takes `ask_question`, rebuilt with every row and id kept, and
    # `questions` holds what the owner asked Ask Hugo, the checked plan, and the answer's data.
    # Only a question's id goes in an event or raw_log, never its text.
    _SCREENS_MIGRATION,
    # 17: what the owner enters about a cash account and a Roth IRA, by hand: a cash account's
    # yearly interest rate (APY) with the day it was quoted, and each Roth contribution with
    # its day and the tax year it counts for. A later APY entry replaces an earlier one; code
    # checks the account's kind, as it does for every money entry.
    _MONEY_ENTRIES_MIGRATION,
    # 18: the voice the owner picked in Settings for a call, as a listed voice's fixed key
    # (`voice.files.VOICES`); NULL keeps the default voice.
    """
    ALTER TABLE owner ADD COLUMN voice TEXT
        CHECK (voice IS NULL OR (length(voice) BETWEEN 1 AND 40 AND voice NOT GLOB '*[^a-z_]*'));
    """,
    # 19: Ask Hugo's conversations. Each question belongs to one; the board shows the current
    # one as a thread, starts a new one, and reopens an old one. Questions from before it are
    # put in one conversation, started when the first of them was asked.
    """
    CREATE TABLE conversations (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at TEXT NOT NULL
    ) STRICT;
    ALTER TABLE questions ADD COLUMN conversation_id INTEGER REFERENCES conversations (id);
    CREATE INDEX questions_conversation ON questions (conversation_id, id);
    INSERT INTO conversations (started_at)
        SELECT min(created_at) FROM questions HAVING count(*) > 0;
    UPDATE questions SET conversation_id = (SELECT max(id) FROM conversations);
    """,
    # 20: the morning brief, one snapshot a day (`hugo.brief.store`): the night's important
    # mail, what waits, and the close, as the card on Home shows them. Like the message ledger
    # it quotes senders and subjects, so its body never goes to raw_log.
    f"""
    CREATE TABLE morning_briefs (
        day        TEXT PRIMARY KEY CHECK (day {_DAY}),
        body       TEXT NOT NULL CHECK (json_valid(body)),
        run_id     TEXT NOT NULL REFERENCES runs (id),
        created_at TEXT NOT NULL
    ) STRICT, WITHOUT ROWID;
    """,
    # 21: notes and pointing. A note is a person, project, or plan of the owner's, and its lines
    # are the owner's own words, a sentence code copied from an email, or an application's
    # state. The CHECKs hold a line from anywhere but the owner as a proposal until the owner
    # keeps it. `note_sources` remembers what was looked at, so a dismissed or deleted line is
    # never proposed again. A point is one "show me where" request; the picture is never
    # stored. `events` and `timers` take the new kinds, rebuilt with every row and id kept.
    _NOTES_MIGRATION,
    # 22: "do it for me". A task is one goal of the owner's that Hugo clicks through. `doing`
    # says the step under way, or the press that waits for the owner's yes, and is cleared when
    # the task ends. One task is open at a time. `events` takes the new kind, rebuilt as before.
    _TASKS_MIGRATION,
    # 23: what code fetched for a question, shown while the model still writes the reply. It is
    # the answer's data and is cleared when the question is answered or refused.
    """
    ALTER TABLE questions ADD COLUMN found TEXT CHECK (found IS NULL OR json_valid(found));
    """,
    # 24: what CareerOps reports. `applications` takes the stage `lead`, a job found and not
    # applied for, and the source `careerops`; rebuilt with every row and id kept. To go back to
    # code from before it: move the leads to `closed`, then set `user_version` to 23.
    _CAREEROPS_MIGRATION,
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


def migrate(conn: sqlite3.Connection, *, target: int = SCHEMA_VERSION) -> int:
    """Apply every migration newer than the file's `user_version`, up to `target`, which only
    tests set lower. Returns the new version."""
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version > SCHEMA_VERSION:
        raise BrainError(
            f"state.db is at schema version {version}, newer than this code ({SCHEMA_VERSION})"
        )
    if version >= target:
        return version
    # SQLite ignores this pragma inside a transaction, so it is set around them.
    foreign_keys = bool(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        for number in range(version + 1, target + 1):
            conn.execute("BEGIN IMMEDIATE")
            # Another process may have applied it while this one waited for the lock.
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) >= number:
                conn.execute("ROLLBACK")
                continue
            try:
                for statement in _split(_MIGRATIONS[number - 1]):
                    conn.execute(statement)
                broken = conn.execute("PRAGMA foreign_key_check").fetchall()
                if broken:
                    raise BrainError(
                        f"migration {number} would leave {len(broken)} broken reference(s)"
                    )
                conn.execute(f"PRAGMA user_version = {number}")
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
    finally:
        conn.execute(f"PRAGMA foreign_keys = {'ON' if foreign_keys else 'OFF'}")
    return target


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
