"""Follow-ups: what the owner asked just before, for a question that leans on it.

Code decides whether a question leans ("What about Roth?"), so one that stands alone reaches the
planner exactly as if it were the first, whatever was asked before it. Only the owner's own
words are carried over, never an answer. This module never imports the model.
"""

import re

from hugo.brain.store import Brain
from hugo.runtime.clock import parse_iso
from hugo.screens.store import FRESH, Question, question

MAX_BEFORE = 2
SHORT = 3  # words: "Last month?" and "Roth IRA" say too little alone

_LEANS = re.compile(
    r"\s*(?:and|or|but|also|then|same|only|just|(?:what|how) about)\b"
    r"|\b(?:it|its|that|those|them|these|ones?|same|instead|else)\b",
    re.IGNORECASE,
)


def leans(text: str) -> bool:
    return _LEANS.search(text) is not None or len(text.split()) <= SHORT


def just_before(brain: Brain, asked: Question) -> list[str]:
    """The questions this one leans on, oldest first: none when it stands alone. Small talk and
    tasks for the PC are not questions about the owner's data."""
    if asked.conversation_id is None or not leans(asked.text):
        return []
    since = parse_iso(asked.created_at) - FRESH
    rows = brain.conn.execute(
        "SELECT id FROM questions WHERE conversation_id = ? AND id < ? ORDER BY id DESC LIMIT 10",
        (asked.conversation_id, asked.id),
    ).fetchall()
    found = [q for (i,) in rows if (q := question(brain, int(i))) is not None]
    return [
        q.text
        for q in found
        if parse_iso(q.created_at) >= since and not (q.answer and (q.answer.chat or q.answer.task))
    ][:MAX_BEFORE][::-1]


__all__ = ["just_before", "leans"]
