"""Moving an application from Ask Hugo: "move Acme to interviewing", "undo".

Code reads what the owner typed, moves the application as the owner's own edit
(`jobsearch.store`), and writes the reply; no model takes part. Only the board's typed box
comes here, so a voice call never moves anything. An application's own text, which may be an
email's, is only ever looked up: the words that ask for a move are always the owner's.
This module never imports the model.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from hugo.brain.store import Brain, Run
from hugo.jobsearch.store import (
    BOARD_STAGES,
    Application,
    JobsError,
    applications,
    live_application,
    owner_edit,
    undo_stage,
)
from hugo.screens.provenance import sender_text_problems
from hugo.screens.tools import STAGE_TITLES

_STAGE_WORDS = {
    **{s: s for s in BOARD_STAGES},
    "leads": "lead",
    "screen": "screening",
    "phone screen": "screening",
    "interview": "interviewing",
    "interviews": "interviewing",
    "offered": "offer",
    "offers": "offer",
    "reject": "rejected",
    "rejection": "rejected",
    "withdraw": "withdrawn",
    "withdrew": "withdrawn",
}
_BEFORE = r"(?:(?:hey|hi|ok|okay|hugo|please|now|(?:can|could|would|will) you)[\s,]+)*"
_AFTER = r"(?:[\s,]+(?:please|now|thanks|thank you))*[\s.!?]*"
_MOVE = re.compile(
    _BEFORE + r"(?:move|mark|set|put|change|update|switch)\s+(?P<name>.*\S)\s+"
    r"(?:to|as|into|in|under)\s+(?:(?:the|an?)\s+)?(?P<stage>[a-z][a-z ]*?)"
    r"(?:\s+(?:stage|column))?" + _AFTER,
    re.IGNORECASE,
)
_UNDO = re.compile(
    _BEFORE
    + r"(?:undo|(?:put|move|take) (?:it|that) back)(?: (?:it|that|the (?:last )?move))?"
    + _AFTER,
    re.IGNORECASE,
)
# Words around a name that are not part of it.
_FILLER = frozenset(
    [
        "a",
        "an",
        "and",
        "application",
        "applications",
        "as",
        "at",
        "column",
        "for",
        "from",
        "in",
        "job",
        "jobs",
        "my",
        "of",
        "one",
        "position",
        "role",
        "stage",
        "status",
        "the",
        "to",
        "with",
    ]
)
_WORD = re.compile(r"\w+")


@dataclass(frozen=True)
class Said:
    """The reply line, and what its card shows (`Answer.job`), if it has one."""

    text: str
    job: dict[str, Any] | None = None


def may_be_move(text: str, last: dict[str, Any] | None, pick: int | None) -> bool:
    """Whether `job_move` may have something to do, before a run is opened for it."""
    following = last is not None and last["kind"] in ("which", "moved")
    return pick is not None or following or _MOVE.fullmatch(_line(text)) is not None


def _line(text: str) -> str:
    return " ".join(text.split())


def job_move(
    brain: Brain, run: Run, text: str, *, last: dict[str, Any] | None, pick: int | None = None
) -> Said | None:
    """Do what the owner typed, if it is a move of an application or follows one; None for
    anything else. `last` is the card of the exchange before, which "undo" and the answer to
    "which one?" are about, and `pick` the application whose button was pressed on it."""
    line = _line(text)
    asked = last if last is not None and last["kind"] == "which" else None
    if pick is not None:
        if asked is None or pick not in [a["id"] for a in asked["apps"]]:
            return Said("That choice has passed. Tell me again which application to move.")
        return _move(brain, run, live_application(brain, pick), asked["to"])
    if last is not None and last["kind"] == "moved" and _UNDO.fullmatch(line):
        return _undo(brain, run, last)
    found = _MOVE.fullmatch(line)
    if found is None:
        return _answered(brain, run, line, asked) if asked is not None else None
    stage = _STAGE_WORDS.get(found["stage"].lower())
    named = _named(found["name"], applications(brain))
    if stage is None:  # a job, but no stage I know; without a job it is not about one at all
        return Said(f"I can move it to {_STAGES_SAID}.") if named else None
    return _choose(brain, run, named, stage)


_STAGES_SAID = (
    ", ".join(STAGE_TITLES[s] for s in BOARD_STAGES[:-1]) + f", or {STAGE_TITLES[BOARD_STAGES[-1]]}"
)


def _answered(brain: Brain, run: Run, line: str, asked: dict[str, Any]) -> Said | None:
    """The owner's words after "which one?", if they fit exactly one that was offered."""
    among = {live_application(brain, a["id"]).id for a in asked["apps"]}
    named = _named(line, [a for a in applications(brain) if a.id in among])
    return _move(brain, run, named[0], asked["to"]) if len(named) == 1 else None


def _choose(brain: Brain, run: Run, named: Sequence[Application], stage: str) -> Said:
    if not named:
        return Said(
            "I found no application by that name, so I moved nothing. Use the company or the "
            "role as the Jobs page shows it."
        )
    movable = [a for a in named if a.stage != stage]
    if len(movable) == 1:
        return _move(brain, run, movable[0], stage)
    if not movable:
        there = "It's" if len(named) == 1 else "They're"
        return Said(f"{there} already in {STAGE_TITLES[stage]}, so I changed nothing.")
    return Said(
        f"{len(movable)} applications match. Which one should go to {STAGE_TITLES[stage]}? "
        "Press it, or tell me its role.",
        {"kind": "which", "to": stage, "apps": [_shown(a) for a in movable]},
    )


def _move(brain: Brain, run: Run, app: Application, stage: str) -> Said:
    try:
        owner_edit(brain, run, app.id, stage=stage)
    except JobsError as exc:
        return Said(f"I moved nothing: {exc}.")
    return Said(
        f"I moved {_name(app)} from {STAGE_TITLES[app.stage]} to {STAGE_TITLES[stage]}.",
        {"kind": "moved", "to": stage, "apps": [_shown(app)]},
    )


def _undo(brain: Brain, run: Run, last: dict[str, Any]) -> Said:
    app = live_application(brain, last["apps"][0]["id"])
    try:
        if app.stage != last["to"]:
            raise JobsError("it has moved again since")
        back = undo_stage(brain, run, app.id)
    except JobsError as exc:
        return Said(f"I changed nothing: {exc}.")
    return Said(f"Done. {_name(app, start=True)} is back in {STAGE_TITLES[back.stage]}.")


def _named(text: str, apps: Sequence[Application]) -> list[Application]:
    """The applications whose company and role hold every word the owner used."""
    words = [w for w in _words(text) if w not in _FILLER]
    if not words:
        return []
    joined = "".join(words)
    return [
        a
        for a in apps
        if set(words) <= set(own := _words(f"{a.company} {a.role}"))
        or (len(joined) >= 4 and joined in "".join(own))  # "JP Morgan" for "JPMorgan"
    ]


def _words(text: str) -> list[str]:
    plain = text.casefold().replace("\N{RIGHT SINGLE QUOTATION MARK}", "'")
    return _WORD.findall(re.sub(r"'s\b", "", plain).replace("'", ""))


def _name(app: Application, *, start: bool = False) -> str:
    """The company in Hugo's own words: only a short, plain name, as it may be an email's."""
    if sender_text_problems(app.company, [{"rows": [{"Company": app.company}]}]):
        return "That application" if start else "that application"
    return app.company


def _shown(app: Application) -> dict[str, Any]:
    return {"id": app.id, "company": app.company, "role": app.role, "stage": app.stage}


__all__ = ["Said", "job_move", "may_be_move"]
