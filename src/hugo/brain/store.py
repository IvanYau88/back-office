"""The brain: runs, the append-only raw log, episodes, facts, and lessons.

Everything Hugo does happens inside a run, and every change to memory is also written to
`raw_log`, so the log alone can explain how memory came to be what it is.

What may be written is checked here, in code, before SQLite sees it:

- Log data is small, structured JSON. Strings are capped at `MAX_LOG_STRING` characters and
  keys that would hold a body or a credential are refused, so a full email or a password
  cannot end up in the log by accident. `Secret` values are refused outright.
- Scopes have one fixed shape (`scopes.check_scope`).
- Only the owner promotes a lesson. The schema refuses it otherwise, and so does this module.
- The owner is a role. Their name, if they gave one, is only in the `owner` profile, and only
  text for people shows it (`OwnerProfile.label`).
"""

import json
import re
import secrets
import sqlite3
import unicodedata
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from hugo.brain.db import BrainError, connect
from hugo.brain.scopes import check_scope
from hugo.secret import Secret

MAX_LOG_STRING = 200
MAX_LOG_BYTES = 4_000
OWNER_FALLBACK = "the owner"  # what text for people says when the owner gave no name
MAX_OWNER_NAME = 60
MAX_MAIL_ADDRESS = 254
FORBIDDEN_LOG_KEYS = frozenset(
    {"body", "html", "text", "content", "raw", "password", "app_password", "secret", "token"}
)

_VOICE_KEY = re.compile(r"[a-z][a-z_]{0,39}")


class LogKind(StrEnum):
    RUN_STARTED = "run_started"
    RUN_FINISHED = "run_finished"
    DECISION = "decision"
    ACTION = "action"
    OUTCOME = "outcome"
    CHECK_FAILED = "check_failed"
    NEEDS_OWNER = "needs_owner"
    CORRECTION = "correction"
    MEMORY_CHANGE = "memory_change"
    LESSON_FIRED = "lesson_fired"


class Actor(StrEnum):
    HUGO = "hugo"  # the model's decision
    CODE = "code"  # anything code did or decided
    OWNER = "owner"  # anything the owner did, said, or approved


class RunStatus(StrEnum):
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class LessonKind(StrEnum):
    RULE = "rule"  # applied by code, never shown to the model
    GUIDANCE = "guidance"  # text the retrieval gate may add to a prompt


class LessonStatus(StrEnum):
    CANDIDATE = "candidate"
    PROMOTED = "promoted"
    RETIRED = "retired"


class FactStatus(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    RETIRED = "retired"


class UnsafeLogDataError(ValueError):
    """Log data was refused because it could hold a body, a credential, or too much text."""


@dataclass(frozen=True)
class Run:
    id: str
    skill: str
    dry_run: bool


@dataclass(frozen=True)
class Fact:
    id: int
    statement: str
    scope: str
    source: str
    status: FactStatus
    created_at: str


@dataclass(frozen=True)
class Lesson:
    id: int
    statement: str
    scope: str
    kind: LessonKind
    rule: Mapping[str, Any] | None
    status: LessonStatus
    produced_by: str
    run_ids: tuple[str, ...]
    fired_count: int
    created_at: str
    promoted_at: str | None
    last_fired_at: str | None


@dataclass(frozen=True)
class OwnerProfile:
    """Whoever set up this install. Empty until `hugo setup` runs."""

    display_name: str | None = None
    mail_address: str | None = None  # personal: never logged
    updated_at: str | None = None
    voice: str | None = None  # the Piper voice the owner picked in Settings; None: the default

    @property
    def label(self) -> str:
        """How text for people names the owner: their name, or "the owner"."""
        return self.display_name or OWNER_FALLBACK


@dataclass(frozen=True)
class Episode:
    id: int
    at: str
    kind: str
    summary: str
    scopes: tuple[str, ...]
    run_id: str


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def new_run_id() -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return f"run-{stamp}-{secrets.token_hex(3)}"


def check_owner_name(name: str) -> str:
    """`name` as one tidy line, or `BrainError` if it cannot be the owner's display name."""
    text = " ".join(name.split())
    if not 1 <= len(text) <= MAX_OWNER_NAME:
        raise BrainError(f"a name must be 1 to {MAX_OWNER_NAME} characters")
    if any(unicodedata.category(char).startswith("C") or char in "{}<>`" for char in text):
        raise BrainError("a name cannot hold control or invisible characters, or {}<>`")
    return text


def check_mail_address(address: str) -> str:
    """`address` in lower case, or `BrainError` if it does not look like one email address."""
    text = address.strip().lower()
    local, at, domain = text.partition("@")
    if not (at and local and "." in domain) or len(text) > MAX_MAIL_ADDRESS:
        raise BrainError("that is not an email address")
    if any(char.isspace() or unicodedata.category(char).startswith("C") for char in text):
        raise BrainError("an email address cannot hold spaces or control characters")
    return text


def check_log_data(data: Mapping[str, Any]) -> str:
    """`data` as compact JSON, or `UnsafeLogDataError` if it may not go in the log."""
    _check_value(data, "data")
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_LOG_BYTES:
        raise UnsafeLogDataError(f"log data is over {MAX_LOG_BYTES} bytes")
    return encoded


def _check_value(value: Any, where: str) -> None:
    if isinstance(value, Secret):
        raise UnsafeLogDataError(f"{where} is a secret")
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise UnsafeLogDataError(f"{where} has a key that is not text")
            if key.lower() in FORBIDDEN_LOG_KEYS:
                raise UnsafeLogDataError(f"{where}.{key} may hold a body or a credential")
            _check_value(item, f"{where}.{key}")
    elif isinstance(value, list | tuple):
        for index, item in enumerate(value):
            _check_value(item, f"{where}[{index}]")
    elif isinstance(value, str):
        if len(value) > MAX_LOG_STRING:
            raise UnsafeLogDataError(f"{where} is over {MAX_LOG_STRING} characters")
    elif value is not None and not isinstance(value, bool | int | float):
        raise UnsafeLogDataError(f"{where} is a {type(value).__name__}, not plain JSON")


class Brain:
    """One open `state.db`. Not shared between threads."""

    def __init__(
        self, conn: sqlite3.Connection, *, after_run: Callable[[Brain], object] | None = None
    ) -> None:
        self._conn = conn
        self._after_run = after_run

    @classmethod
    def open(cls, path: Path, *, after_run: Callable[[Brain], object] | None = None) -> Brain:
        """Open `path`. `after_run` is called once each run has finished and been committed,
        which is how `MEMORY.md` is rebuilt after every run (`mirror.mirror_after_runs`)."""
        return cls(connect(path), after_run=after_run)

    def close(self) -> None:
        self._conn.close()

    @property
    def conn(self) -> sqlite3.Connection:
        """For read-only queries by the mirror and the CLI."""
        return self._conn

    # --- runs and the raw log ------------------------------------------------------------

    @contextmanager
    def run(self, skill: str, *, dry_run: bool) -> Iterator[Run]:
        """A run from start to finish. It ends `failed` if the block raises."""
        run = self.start_run(skill, dry_run=dry_run)
        try:
            yield run
        except BaseException as exc:
            self.finish_run(run, RunStatus.FAILED, {"error": type(exc).__name__})
            raise
        self.finish_run(run, RunStatus.DONE)

    def start_run(self, skill: str, *, dry_run: bool) -> Run:
        run = Run(id=new_run_id(), skill=skill, dry_run=dry_run)
        with self._transaction():
            self._conn.execute(
                "INSERT INTO runs (id, skill, dry_run, started_at, status) VALUES (?, ?, ?, ?, ?)",
                (run.id, skill, int(dry_run), now_iso(), RunStatus.RUNNING),
            )
            self._log(run, LogKind.RUN_STARTED, Actor.CODE, data={"dry_run": dry_run})
        return run

    def finish_run(
        self, run: Run, status: RunStatus, data: Mapping[str, Any] | None = None
    ) -> None:
        if status is RunStatus.RUNNING:
            raise BrainError("a run cannot finish as running")
        with self._transaction():
            self._conn.execute(
                "UPDATE runs SET status = ?, finished_at = ? WHERE id = ? AND status = 'running'",
                (status, now_iso(), run.id),
            )
            finished = {"status": status, **(data or {})}
            self._log(run, LogKind.RUN_FINISHED, Actor.CODE, data=finished)
        if self._after_run is not None:
            self._after_run(self)

    def log(
        self,
        run: Run,
        kind: LogKind,
        actor: Actor,
        *,
        item_ref: str | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> int:
        """Append one entry to `raw_log` and return its id."""
        if kind in (LogKind.RUN_STARTED, LogKind.RUN_FINISHED):
            raise BrainError("run start and finish are logged by start_run and finish_run")
        with self._transaction():
            return self._log(run, kind, actor, item_ref=item_ref, data=data)

    def _log(
        self,
        run: Run,
        kind: LogKind,
        actor: Actor,
        *,
        item_ref: str | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> int:
        encoded = check_log_data(data or {})
        if item_ref is not None and (len(item_ref) > MAX_LOG_STRING or "\n" in item_ref):
            raise UnsafeLogDataError("an item reference must be one short line")
        cursor = self._conn.execute(
            "INSERT INTO raw_log (at, run_id, kind, actor, skill, item_ref, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (now_iso(), run.id, kind, actor, run.skill, item_ref, encoded),
        )
        return int(cursor.lastrowid or 0)

    # --- episodes ------------------------------------------------------------------------

    def add_episode(
        self,
        run: Run,
        kind: str,
        summary: str,
        *,
        scopes: Sequence[str] = (),
        at: str | None = None,
        log_id: int | None = None,
    ) -> int:
        """A dated event, in one short line written by code."""
        checked = [check_scope(scope) for scope in scopes]
        if not summary.strip() or len(summary) > 300 or "\n" in summary:
            raise BrainError("an episode summary is one line of 1 to 300 characters")
        with self._transaction():
            cursor = self._conn.execute(
                "INSERT INTO episodes (at, kind, summary, scopes, run_id, log_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (at or now_iso(), kind, summary, json.dumps(checked), run.id, log_id),
            )
            episode_id = int(cursor.lastrowid or 0)
            self._log(
                run,
                LogKind.MEMORY_CHANGE,
                Actor.CODE,
                item_ref=f"episode:{episode_id}",
                data={"change": "episode_added", "kind": kind},
            )
            return episode_id

    def episodes(self, *, limit: int = 20) -> list[Episode]:
        rows = self._conn.execute(
            "SELECT * FROM episodes ORDER BY at DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [
            Episode(
                id=row["id"],
                at=row["at"],
                kind=row["kind"],
                summary=row["summary"],
                scopes=tuple(json.loads(row["scopes"])),
                run_id=row["run_id"],
            )
            for row in rows
        ]

    # --- facts ---------------------------------------------------------------------------

    def state_fact(self, run: Run, statement: str, *, scope: str = "general") -> int:
        """A fact the owner states. It is approved as it is written."""
        return self._add_fact(run, statement, scope, source=Actor.OWNER, approved=True)

    def propose_fact(self, run: Run, statement: str, *, scope: str = "general") -> int:
        """A fact Hugo proposes. It is not used until the owner approves it."""
        return self._add_fact(run, statement, scope, source=Actor.HUGO, approved=False)

    def _add_fact(
        self, run: Run, statement: str, scope: str, *, source: str, approved: bool
    ) -> int:
        statement = _one_line(statement, 500, "a fact")
        scope = check_scope(scope)
        at = now_iso()
        status = FactStatus.APPROVED if approved else FactStatus.PROPOSED
        with self._transaction():
            cursor = self._conn.execute(
                "INSERT INTO facts (statement, scope, source, status, created_at, approved_at, "
                "run_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (statement, scope, source, status, at, at if approved else None, run.id),
            )
            fact_id = int(cursor.lastrowid or 0)
            actor = Actor.OWNER if source == Actor.OWNER else Actor.HUGO
            self._log(
                run,
                LogKind.MEMORY_CHANGE,
                actor,
                item_ref=f"fact:{fact_id}",
                data={"change": "fact_added", "status": status, "scope": scope},
            )
        return fact_id

    def approve_fact(self, run: Run, fact_id: int) -> None:
        self._set_fact_status(run, fact_id, FactStatus.APPROVED, "approved_at", "proposed")

    def retire_fact(self, run: Run, fact_id: int) -> None:
        self._set_fact_status(run, fact_id, FactStatus.RETIRED, "retired_at", None)

    def _set_fact_status(
        self, run: Run, fact_id: int, status: FactStatus, column: str, required: str | None
    ) -> None:
        with self._transaction():
            row = self._conn.execute("SELECT status FROM facts WHERE id = ?", (fact_id,)).fetchone()
            if row is None:
                raise BrainError(f"no fact {fact_id}")
            if required is not None and row["status"] != required:
                raise BrainError(f"fact {fact_id} is {row['status']}, not {required}")
            if row["status"] == FactStatus.RETIRED:
                raise BrainError(f"fact {fact_id} is already retired")
            self._conn.execute(
                f"UPDATE facts SET status = ?, {column} = ? WHERE id = ?",
                (status, now_iso(), fact_id),
            )
            self._log(
                run,
                LogKind.MEMORY_CHANGE,
                Actor.OWNER,
                item_ref=f"fact:{fact_id}",
                data={"change": f"fact_{status}"},
            )

    def facts(self, *, statuses: Sequence[FactStatus] = (FactStatus.APPROVED,)) -> list[Fact]:
        marks = ",".join("?" * len(statuses))
        rows = self._conn.execute(
            f"SELECT * FROM facts WHERE status IN ({marks}) ORDER BY id", tuple(statuses)
        ).fetchall()
        return [_fact(row) for row in rows]

    def facts_in(self, scopes: Sequence[str]) -> list[Fact]:
        """Approved facts in exactly these scopes."""
        if not scopes:
            return []
        marks = ",".join("?" * len(scopes))
        rows = self._conn.execute(
            f"SELECT * FROM facts WHERE status = 'approved' AND scope IN ({marks}) ORDER BY id",
            tuple(scopes),
        ).fetchall()
        return [_fact(row) for row in rows]

    # --- the owner -----------------------------------------------------------------------

    def owner(self) -> OwnerProfile:
        """The owner's profile, or an empty one before `hugo setup`."""
        row = self._conn.execute("SELECT * FROM owner WHERE id = 1").fetchone()
        if row is None:
            return OwnerProfile()
        return OwnerProfile(
            row["display_name"], row["mail_address"], row["updated_at"], row["voice"]
        )

    def set_owner(self, run: Run, *, display_name: str | None, mail_address: str | None) -> None:
        """Save the owner's profile. The log records which fields are set, never their values."""
        name = None if display_name is None else check_owner_name(display_name)
        address = None if mail_address is None else check_mail_address(mail_address)
        with self._transaction():
            self._conn.execute(
                "INSERT INTO owner (id, display_name, mail_address, updated_at, run_id) "
                "VALUES (1, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET "
                "display_name = excluded.display_name, mail_address = excluded.mail_address, "
                "updated_at = excluded.updated_at, run_id = excluded.run_id",
                (name, address, now_iso(), run.id),
            )
            self._log(
                run,
                LogKind.MEMORY_CHANGE,
                Actor.OWNER,
                item_ref="owner",
                data={
                    "change": "owner_profile_set",
                    "display_name": name is not None,
                    "mail_address": address is not None,
                },
            )

    def set_voice(self, run: Run, voice: str) -> None:
        """Save the voice the owner picked: a listed voice's fixed key, which the caller checks
        against `voice.files.VOICES`; the schema allows only a short lowercase name."""
        if not _VOICE_KEY.fullmatch(voice):
            raise ValueError("a voice is a short lowercase name")
        with self._transaction():
            self._conn.execute(
                "INSERT INTO owner (id, voice, updated_at, run_id) VALUES (1, ?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET voice = excluded.voice, "
                "updated_at = excluded.updated_at, run_id = excluded.run_id",
                (voice, now_iso(), run.id),
            )
            self._log(
                run,
                LogKind.MEMORY_CHANGE,
                Actor.OWNER,
                item_ref="owner",
                data={"change": "voice_set", "voice": voice},
            )

    # --- lessons -------------------------------------------------------------------------

    def add_candidate_lesson(
        self,
        run: Run,
        statement: str,
        *,
        scope: str,
        produced_by: str,
        run_ids: Sequence[str],
        rule: Mapping[str, Any] | None = None,
    ) -> int:
        """A candidate lesson with its provenance. `rule` makes it a code rule."""
        statement = _one_line(statement, 500, "a lesson")
        scope = check_scope(scope)
        produced_by = _one_line(produced_by, 80, "produced_by")
        if not run_ids:
            raise BrainError("a lesson needs the run ids behind it")
        kind = LessonKind.RULE if rule is not None else LessonKind.GUIDANCE
        encoded_rule = None if rule is None else check_log_data(rule)
        with self._transaction():
            cursor = self._conn.execute(
                "INSERT INTO lessons (statement, scope, kind, rule, status, produced_by, "
                "created_at) VALUES (?, ?, ?, ?, 'candidate', ?, ?)",
                (statement, scope, kind, encoded_rule, produced_by, now_iso()),
            )
            lesson_id = int(cursor.lastrowid or 0)
            self._conn.executemany(
                "INSERT INTO lesson_runs (lesson_id, run_id) VALUES (?, ?)",
                [(lesson_id, run_id) for run_id in dict.fromkeys(run_ids)],
            )
            self._log(
                run,
                LogKind.MEMORY_CHANGE,
                Actor.CODE,
                item_ref=f"lesson:{lesson_id}",
                data={"change": "lesson_candidate", "kind": kind, "scope": scope},
            )
        return lesson_id

    def promote_lesson(self, run: Run, lesson_id: int, *, approved_by: Actor) -> None:
        """Promote a candidate. Only the owner can, and the schema refuses anyone else too."""
        if approved_by is not Actor.OWNER:
            raise BrainError("only the owner promotes a lesson")
        with self._transaction():
            row = self._lesson_row(lesson_id)
            if row["status"] != LessonStatus.CANDIDATE:
                raise BrainError(f"lesson {lesson_id} is {row['status']}, not a candidate")
            self._conn.execute(
                "UPDATE lessons SET status = 'promoted', promoted_by = 'owner', promoted_at = ? "
                "WHERE id = ?",
                (now_iso(), lesson_id),
            )
            self._log(
                run,
                LogKind.MEMORY_CHANGE,
                Actor.OWNER,
                item_ref=f"lesson:{lesson_id}",
                data={"change": "lesson_promoted"},
            )

    def retire_lesson(
        self, run: Run, lesson_id: int, *, actor: Actor = Actor.OWNER, why: str | None = None
    ) -> None:
        """Retire a lesson. The owner retires by hand; code retires a candidate its own
        evidence has since contradicted, and says why."""
        if actor is Actor.HUGO:
            raise BrainError("the model never retires a lesson")
        with self._transaction():
            row = self._lesson_row(lesson_id)
            if row["status"] == LessonStatus.RETIRED:
                raise BrainError(f"lesson {lesson_id} is already retired")
            if actor is Actor.CODE and row["status"] != LessonStatus.CANDIDATE:
                raise BrainError("code retires only candidates: a promoted lesson is the owner's")
            self._conn.execute(
                "UPDATE lessons SET status = 'retired', retired_at = ? WHERE id = ?",
                (now_iso(), lesson_id),
            )
            self._log(
                run,
                LogKind.MEMORY_CHANGE,
                actor,
                item_ref=f"lesson:{lesson_id}",
                data={"change": "lesson_retired", "why": why},
            )

    def record_fired(self, run: Run, lesson_ids: Sequence[int], *, item_ref: str | None) -> None:
        """Count each promoted lesson that settled or shaped a decision in this run."""
        with self._transaction():
            for lesson_id in dict.fromkeys(lesson_ids):
                row = self._lesson_row(lesson_id)
                if row["status"] != LessonStatus.PROMOTED:
                    raise BrainError(f"lesson {lesson_id} is not promoted and cannot fire")
                self._conn.execute(
                    "UPDATE lessons SET fired_count = fired_count + 1, last_fired_at = ? "
                    "WHERE id = ?",
                    (now_iso(), lesson_id),
                )
                self._log(
                    run,
                    LogKind.LESSON_FIRED,
                    Actor.CODE,
                    item_ref=item_ref,
                    data={"lesson": lesson_id},
                )

    def lessons(self, *, statuses: Sequence[LessonStatus] = tuple(LessonStatus)) -> list[Lesson]:
        marks = ",".join("?" * len(statuses))
        rows = self._conn.execute(
            f"SELECT * FROM lessons WHERE status IN ({marks}) ORDER BY id", tuple(statuses)
        ).fetchall()
        return [self._lesson(row) for row in rows]

    def promoted_lessons_in(self, scopes: Sequence[str]) -> list[Lesson]:
        if not scopes:
            return []
        marks = ",".join("?" * len(scopes))
        rows = self._conn.execute(
            f"SELECT * FROM lessons WHERE status = 'promoted' AND scope IN ({marks}) "
            "ORDER BY fired_count DESC, id",
            tuple(scopes),
        ).fetchall()
        return [self._lesson(row) for row in rows]

    def _lesson_row(self, lesson_id: int) -> sqlite3.Row:
        row = self._conn.execute("SELECT * FROM lessons WHERE id = ?", (lesson_id,)).fetchone()
        if row is None:
            raise BrainError(f"no lesson {lesson_id}")
        return row  # type: ignore[no-any-return]

    def _lesson(self, row: sqlite3.Row) -> Lesson:
        run_ids = tuple(
            r[0]
            for r in self._conn.execute(
                "SELECT lr.run_id FROM lesson_runs lr JOIN runs r ON r.id = lr.run_id "
                "WHERE lr.lesson_id = ? ORDER BY r.rowid",
                (row["id"],),
            )
        )
        return Lesson(
            id=row["id"],
            statement=row["statement"],
            scope=row["scope"],
            kind=LessonKind(row["kind"]),
            rule=None if row["rule"] is None else json.loads(row["rule"]),
            status=LessonStatus(row["status"]),
            produced_by=row["produced_by"],
            run_ids=run_ids,
            fired_count=row["fired_count"],
            created_at=row["created_at"],
            promoted_at=row["promoted_at"],
            last_fired_at=row["last_fired_at"],
        )

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """One transaction for several changes, which then all happen or none do."""
        with self._transaction():
            yield

    # --- internals -----------------------------------------------------------------------

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        """One transaction, or a part of the one already open."""
        if self._conn.in_transaction:
            yield
            return
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")


def _fact(row: sqlite3.Row) -> Fact:
    return Fact(
        id=row["id"],
        statement=row["statement"],
        scope=row["scope"],
        source=row["source"],
        status=FactStatus(row["status"]),
        created_at=row["created_at"],
    )


def _one_line(value: str, limit: int, what: str) -> str:
    text = " ".join(value.split())
    if not text or len(text) > limit:
        raise BrainError(f"{what} must be 1 to {limit} characters")
    return text
