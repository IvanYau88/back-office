"""Whether the model server served the configured model when it was last checked.

The model client writes it, and only when it changes: a `check_failed` entry when the check
before a run's first model call fails, with the cause its error names, and an `outcome` entry
when a later check passes again. So a steady state adds nothing to `raw_log`, and the newest
entry is the state now. The Hub reads it to show "model unavailable" while it lasts, without
importing or calling the model. The cause is text code built from the error's class and the
server's address and model list, never anything the server or an email wrote.
"""

import json
import sqlite3
from dataclasses import dataclass

from hugo.brain.store import Actor, Brain, LogKind, Run

MODEL_REF = "model:server"
MAX_CAUSE = 200


@dataclass(frozen=True)
class ModelHealth:
    ok: bool
    cause: str | None
    since: str  # when this state began, as stored in raw_log


def model_health(conn: sqlite3.Connection) -> ModelHealth | None:
    """The newest state, or None if no check was ever recorded (the same as available)."""
    row = conn.execute(
        "SELECT at, data FROM raw_log WHERE item_ref = ? ORDER BY id DESC LIMIT 1", (MODEL_REF,)
    ).fetchone()
    if row is None:
        return None
    data = json.loads(row[1])
    cause = data.get("cause")
    return ModelHealth(
        ok=data.get("model") == "available",
        cause=cause if isinstance(cause, str) else None,
        since=row[0],
    )


def record_model_health(brain: Brain, run: Run, *, ok: bool, cause: str | None = None) -> bool:
    """Log the state if it changed (a new cause counts as a change). Returns whether it did."""
    cause = None if ok else (cause or "the model server failed its check")[:MAX_CAUSE]
    current = model_health(brain.conn)
    if ok and (current is None or current.ok):
        return False
    if not ok and current is not None and not current.ok and current.cause == cause:
        return False
    brain.log(
        run,
        LogKind.OUTCOME if ok else LogKind.CHECK_FAILED,
        Actor.CODE,
        item_ref=MODEL_REF,
        data={"model": "available"} if ok else {"model": "unavailable", "cause": cause},
    )
    return True
