"""Write the morning brief: code gathers it (`store.gather`), and the model words only its
opening, one to three sentences from counts and percentages (`store.figures`).

The opening is kept only if every number and name in it is one of those figures and each count
sits beside what it counts; else, or with no model, code's own sentence stands in, so the
brief never goes missing.
"""

import re
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime

from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.brief.store import MorningBrief, figures, gather, save
from hugo.config import AppConfig
from hugo.model.client import DecisionStatus, ModelClient
from hugo.runtime.clock import iso
from hugo.screens.planner import reply_problems
from hugo.skills.loader import Skill, load_skill

BRIEF_WORDS_SKILL = "morning-brief"
_SMALL = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
# What a sentence may count, and the figure that count must equal.
_COUNTED = (
    (r"important (?:overnight )?e?mails?", "Important emails overnight"),
    (r"(?:headlines?|news)", "Headlines that matter to the portfolio"),
    (r"(?:job )?steps? (?:is |are )?overdue|overdue (?:job )?steps?", "Job steps overdue"),
)
_ABOUT = re.compile(r"e?mail|step|portfolio|headline|news")


def write_brief(
    brain: Brain, run: Run, config: AppConfig, model: ModelClient | None, *, now: datetime
) -> MorningBrief:
    brief = gather(brain, config, now=now)
    given = figures(brief)
    opening = None
    if model is not None:
        try:
            skill = load_skill(
                config.paths.skills_dir, BRIEF_WORDS_SKILL, owner=brain.owner().display_name
            )
            opening = _opening(run, skill, model, given, brief.day)
        except Exception as exc:  # the brief matters more than its wording
            brain.log(
                run,
                LogKind.CHECK_FAILED,
                Actor.CODE,
                item_ref=f"brief:{brief.day}",
                data={"model": "failed", "error": type(exc).__name__},
            )
    brief = replace(
        brief,
        opening=opening or plain_opening(brief),
        written_by="model" if opening else "code",
        created_at=iso(now),
    )
    save(brain, run, brief)
    return brief


def _opening(
    run: Run,
    skill: Skill,
    model: ModelClient,
    given: Mapping[str, str],
    day: str,
) -> str | None:
    decision = model.decide(
        run,
        skill,
        {"figures": dict(given)},
        checks=[lambda output: opening_problems(str(output.get("opening", "")), given)],
        item_ref=f"brief:{day}",
    )
    if decision.status is not DecisionStatus.OK or decision.output is None:
        return None
    return " ".join(str(decision.output["opening"]).split())


def opening_problems(text: str, given: Mapping[str, str]) -> list[str]:
    """Why the model's opening may not be shown: `reply_problems`, a count beside the wrong
    thing, important mail left out, or the portfolio said to go the other way."""
    problems = reply_problems(text, [{"about": "Morning brief", "figures": dict(given)}])
    low = text.casefold()
    for noun, label in _COUNTED:
        want = given.get(label, "0")
        for said in re.findall(rf"\b(\d+|{'|'.join(_SMALL)}) (?:new |more )?(?:{noun})\b", low):
            number = str(_SMALL.index(said)) if said in _SMALL else said
            if number != want:
                problems.append(f'"{label}" is {want}, not {said}')
    if "important" not in low:
        problems.append("say how many important emails came overnight")
    if any(not _ABOUT.search(s) for s in re.split(r"(?<=[.!?])\s+", low.strip())):
        problems.append("end after the last figure: every sentence must be about one of them")
    way = given.get("Portfolio at the last close", "")
    wrong = {
        "up": r"\b(?:down|fell|lost|dropped|lower)\b",
        "down": r"\b(?:up|rose|gained|higher)\b",
    }
    pattern = wrong.get(way.split(" ")[0])
    if pattern and re.search(pattern, low):
        problems.append(f'the portfolio was "{way}": say it went that way')
    return problems


def plain_opening(brief: MorningBrief) -> str:
    """Code's own opening, for when the model has none that passes."""
    n = brief.important
    text = (
        "No important emails came in overnight."
        if n == 0
        else f"{n} important email{'s' if n != 1 else ''} came in overnight."
    )
    way = figures(brief).get("Portfolio at the last close")
    if way == "flat":
        text += " Your portfolio was flat at the last close."
    elif way:
        text += f" Your portfolio was {way} at the last close."
    return text


__all__ = ["opening_problems", "plain_opening", "write_brief"]
