"""Stage 6c: deferred approvals. Hugo proposes mail moves; only the owner approves them.

- Runtime triage turns each email it labelled and would move into a pending action: one move,
  only into a folder under `Hugo/`, which the schema and `mail/policy.py` both enforce.
  Proposing changes nothing in the mailbox. A pending action expires after `EXPIRE_DAYS`,
  and one whose email Hugo now plans to send elsewhere goes stale.
- The owner approves or rejects locally (`hugo actions`). Approving needs live moves on
  (`allow_moves = true`), so an approval can never wait for the day they are turned on; each
  approval becomes an event, deduplicated on the action.
- The worker runs approved actions without the model. It claims each as `executing` and
  commits before the move, then re-checks: live moves still on, the ledger shows no move, the
  email is still in its folder under the same UIDVALIDITY. Anything else makes it stale. After
  the move, the ledger and the action are updated in one commit. A worker killed between the
  move and that commit finds, on the retry, the email gone from its folder and in the target:
  the action is done, and nothing moves twice.
- Deleting, sending, replying, and unsubscribing are not actions: no approval can unlock them.
"""

import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from hugo.brain.db import BrainError
from hugo.brain.mailstate import ACCOUNT
from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.config import AppConfig
from hugo.mail.imap import Folder, MailClient, MailError
from hugo.mail.policy import MailPolicyError, is_hugo_folder
from hugo.runtime.base import JobResult
from hugo.runtime.clock import iso
from hugo.runtime.store import Event, EventKind, add_event

EXPIRE_DAYS = 7
ACTIONS_SKILL = "approved-actions"


class LiveMovesOffError(MailPolicyError):
    """Approving or running a move needs live moves on, which is the owner's setting."""


@dataclass(frozen=True)
class Action:
    id: int
    kind: str
    folder: str
    uidvalidity: int
    uid: int
    message_id: str
    target: str
    label: str
    status: str
    reason: str | None
    created_at: str
    expires_at: str
    subject: str = ""  # from the ledger, shown locally only

    @property
    def pointer(self) -> str:
        return f"yahoo:{self.folder}:{self.uidvalidity}:{self.uid}"


def actions(brain: Brain, *, statuses: Sequence[str] = ("pending",)) -> list[Action]:
    marks = ",".join("?" * len(statuses))
    rows = brain.conn.execute(
        f"SELECT a.*, coalesce(m.subject, '') AS subject FROM pending_actions a "
        f"LEFT JOIN messages m ON m.account = a.account AND m.folder = a.folder "
        f"AND m.uidvalidity = a.uidvalidity AND m.uid = a.uid "
        f"WHERE a.status IN ({marks}) ORDER BY a.id",
        tuple(statuses),
    ).fetchall()
    return [_action(row) for row in rows]


def action(brain: Brain, action_id: int) -> Action:
    found = brain.conn.execute(
        "SELECT a.*, '' AS subject FROM pending_actions a WHERE id = ?", (action_id,)
    ).fetchone()
    if found is None:
        raise BrainError(f"no action {action_id}")
    return _action(found)


def propose_moves(brain: Brain, run: Run, run_ids: Sequence[str], *, now: datetime) -> list[int]:
    """Pending moves for the mail these runs labelled and would move. Returns the new ids."""
    expire(brain, run, now=now)
    if not run_ids:
        return []
    marks = ",".join("?" * len(run_ids))
    rows = brain.conn.execute(
        f"SELECT * FROM messages WHERE account = ? AND run_id IN ({marks}) "
        f"AND status = 'labelled' AND planned_folder IS NOT NULL AND moved_to IS NULL "
        f"ORDER BY id",
        (ACCOUNT, *run_ids),
    ).fetchall()
    new: list[int] = []
    with brain.transaction():
        for row in rows:
            target = row["planned_folder"]
            if not is_hugo_folder(target) or target == "Hugo":
                continue
            superseded = brain.conn.execute(
                "UPDATE pending_actions SET status = 'stale', reason = 'Hugo now plans another "
                "folder' WHERE account = ? AND folder = ? AND uidvalidity = ? AND uid = ? "
                "AND target != ? AND status = 'pending' RETURNING id",
                (ACCOUNT, row["folder"], row["uidvalidity"], row["uid"], target),
            ).fetchall()
            for old in superseded:
                _log(brain, run, old["id"], "action_stale", reason="superseded")
            cursor = brain.conn.execute(
                "INSERT INTO pending_actions (kind, account, folder, uidvalidity, uid, "
                "message_id, target, label, status, run_id, created_at, expires_at) "
                "VALUES ('move', ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?) "
                "ON CONFLICT (account, folder, uidvalidity, uid, target) DO NOTHING",
                (
                    ACCOUNT,
                    row["folder"],
                    row["uidvalidity"],
                    row["uid"],
                    row["message_id"],
                    target,
                    row["label"],
                    run.id,
                    iso(now),
                    iso(now + timedelta(days=EXPIRE_DAYS)),
                ),
            )
            if cursor.rowcount:
                action_id = int(cursor.lastrowid or 0)
                new.append(action_id)
                _log(brain, run, action_id, "action_proposed", target=target)
    return new


def expire(brain: Brain, run: Run, *, now: datetime) -> list[int]:
    with brain.transaction():
        expired = brain.conn.execute(
            "UPDATE pending_actions SET status = 'expired' WHERE status = 'pending' "
            "AND expires_at <= ? RETURNING id",
            (iso(now),),
        ).fetchall()
        for row in expired:
            _log(brain, run, row["id"], "action_expired")
    return [row["id"] for row in expired]


def approve(
    brain: Brain, run: Run, ids: Sequence[int], *, config: AppConfig, now: datetime
) -> list[int]:
    """The owner approves pending moves. Each becomes an event for the worker; returns them."""
    if not config.triage.allow_moves:
        raise LiveMovesOffError(
            "live moves are off: set allow_moves = true in hugo.toml before approving a move"
        )
    events: list[int] = []
    with brain.transaction():
        for action_id in ids:
            current = action(brain, action_id)
            if current.status != "pending":
                raise BrainError(f"action {action_id} is {current.status}, not pending")
            brain.conn.execute(
                "UPDATE pending_actions SET status = 'approved', decided_by = 'owner', "
                "decided_at = ? WHERE id = ?",
                (iso(now), action_id),
            )
            _log(brain, run, action_id, "action_approved", actor=Actor.OWNER)
            event_id = add_event(
                brain,
                run,
                source="owner",
                source_id=f"action:{action_id}",
                kind=EventKind.ACTION_APPROVED,
                payload={"action": action_id},
                now=now,
            )
            if event_id is not None:
                brain.conn.execute(
                    "UPDATE pending_actions SET event_id = ? WHERE id = ?", (event_id, action_id)
                )
                events.append(event_id)
    return events


def reject(brain: Brain, run: Run, ids: Sequence[int], *, now: datetime) -> None:
    with brain.transaction():
        for action_id in ids:
            current = action(brain, action_id)
            if current.status != "pending":
                raise BrainError(f"action {action_id} is {current.status}, not pending")
            brain.conn.execute(
                "UPDATE pending_actions SET status = 'rejected', decided_by = 'owner', "
                "decided_at = ? WHERE id = ?",
                (iso(now), action_id),
            )
            _log(brain, run, action_id, "action_rejected", actor=Actor.OWNER)


class ActionJob:
    """Runs approved moves. Never calls the model."""

    skill = ACTIONS_SKILL

    @property
    def dry_run(self) -> bool:
        """A run that may move mail is live; with live moves off, it moves nothing."""
        return not self._config.triage.allow_moves

    def __init__(
        self,
        config: AppConfig,
        *,
        open_mail: Callable[[bool], MailClient],
        clock: Callable[[], datetime],
    ) -> None:
        self._config = config
        self._open_mail = open_mail
        self._clock = clock

    def __call__(
        self, brain: Brain, run: Run, events: Sequence[Event], *, earlier: Sequence[str]
    ) -> JobResult:
        ids = [int(str(e.payload["action"])) for e in events]
        todo = [action(brain, i) for i in ids]
        todo = [a for a in todo if a.status in ("approved", "executing")]
        if not todo:
            return JobResult(counts={"moved": 0, "stale": 0})
        if not self._config.triage.allow_moves or run.dry_run:
            for item in todo:
                _finish(brain, run, item, "stale", reason="live moves are off", now=self._clock())
            return JobResult(counts={"moved": 0, "stale": len(todo)})
        mail = self._open_mail(True)
        moved = stale = 0
        try:
            if not mail.can_move:
                raise MailPolicyError("the server does not offer MOVE, so Hugo moves nothing")
            existing = mail.folders()
            for item in todo:
                if _execute(brain, run, mail, item, existing, now=self._clock()):
                    moved += 1
                else:
                    stale += 1
        finally:
            mail.close()
        return JobResult(counts={"moved": moved, "stale": stale})


def _execute(
    brain: Brain, run: Run, mail: MailClient, item: Action, existing: list[Folder], *, now: datetime
) -> bool:
    """Re-check one approved move and make it. True if the email is now in the target."""
    resumed = item.status == "executing"
    if not resumed:
        with brain.transaction():
            brain.conn.execute(
                "UPDATE pending_actions SET status = 'executing' WHERE id = ? AND status = "
                "'approved'",
                (item.id,),
            )
            _log(brain, run, item.id, "action_executing")
    ledger = brain.conn.execute(
        "SELECT moved_to FROM messages WHERE account = ? AND folder = ? AND uidvalidity = ? "
        "AND uid = ?",
        (ACCOUNT, item.folder, item.uidvalidity, item.uid),
    ).fetchone()
    if ledger is not None and ledger["moved_to"] is not None:
        _finish(brain, run, item, "stale", reason="the ledger shows it already moved", now=now)
        return False
    try:
        same = mail.open(item.folder) == item.uidvalidity
        there = same and item.uid in mail.recent_uids(None)
    except MailError:
        same = there = False
    if not there:
        if resumed and item.message_id and _in_target(mail, item):
            _finish(brain, run, item, "done", reason="moved before a crash", now=now, moved=True)
            return True
        why = "the folder changed UIDVALIDITY" if not same else "no longer in its folder"
        _finish(brain, run, item, "stale", reason=why, now=now)
        return False
    mail.ensure_folder("Hugo", existing)
    mail.ensure_folder(item.target, existing)
    existing.extend([Folder("Hugo", ()), Folder(item.target, ())])
    mail.open(item.folder)
    mail.move(item.uid, item.target)
    _finish(brain, run, item, "done", reason=None, now=now, moved=True)
    return True


def _in_target(mail: MailClient, item: Action) -> bool:
    try:
        found = mail.find_message_ids(item.target, [item.message_id]).get(item.message_id)
    except MailError:
        return False
    return bool(found)


def _finish(
    brain: Brain,
    run: Run,
    item: Action,
    status: str,
    *,
    reason: str | None,
    now: datetime,
    moved: bool = False,
) -> None:
    with brain.transaction():
        brain.conn.execute(
            "UPDATE pending_actions SET status = ?, reason = ?, done_at = ? WHERE id = ?",
            (status, reason, iso(now) if status == "done" else None, item.id),
        )
        if moved:
            brain.conn.execute(
                "UPDATE messages SET moved_to = ?, updated_at = ? WHERE account = ? AND "
                "folder = ? AND uidvalidity = ? AND uid = ?",
                (item.target, iso(now), ACCOUNT, item.folder, item.uidvalidity, item.uid),
            )
        _log(
            brain,
            run,
            item.id,
            f"action_{status}",
            reason=reason,
            moved_to=item.target if moved else None,
        )


def _log(
    brain: Brain,
    run: Run,
    action_id: int,
    change: str,
    *,
    actor: Actor = Actor.CODE,
    **data: object,
) -> None:
    brain.log(
        run,
        LogKind.ACTION if change in ("action_executing", "action_done") else LogKind.MEMORY_CHANGE,
        actor,
        item_ref=f"action:{action_id}",
        data={"change": change, **{k: v for k, v in data.items() if v is not None}},
    )


def _action(row: sqlite3.Row) -> Action:
    return Action(
        id=row["id"],
        kind=row["kind"],
        folder=row["folder"],
        uidvalidity=row["uidvalidity"],
        uid=row["uid"],
        message_id=row["message_id"],
        target=row["target"],
        label=row["label"],
        status=row["status"],
        reason=row["reason"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        subject=row["subject"],
    )
