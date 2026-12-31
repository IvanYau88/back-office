"""Measure the screen planner on a written question set: `hugo screens eval`.

A set is a JSON list in `evals/screen-questions/`: dev to tune on, and test, held out, to run
once. Each question names the tools a correct plan must use (an inner list means any one of
them), or says it must be refused. With `--db`, the tools run on that file and a plan with a
summary block writes its summary, so the summary checks are measured too: give it a throwaway
copy of a made-up world, never the real `state.db`.

`answers.json` holds what a right reply says in that made-up world. It is graded apart from the
checks that Hugo itself retries on, because a reply that passed those can still be wrong.
"""

import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from hugo.brain.store import Brain
from hugo.model.client import DecisionStatus, ModelClient
from hugo.screens.answer import Outcome, Skills, answer_question
from hugo.screens.catalog import TOOLS
from hugo.screens.planner import PLAN_SKILL, REPLY_SKILL
from hugo.screens.provenance import is_sender_problem
from hugo.screens.tools import Where

EVAL_SKILL = "screen-eval"


class ScreenEvalError(Exception):
    """A question set is missing or malformed."""


@dataclass(frozen=True)
class Question:
    id: str
    group: str
    question: str
    tools: tuple[tuple[str, ...], ...]  # each entry: any one of these tools
    refuse: bool
    chat: bool = False  # small talk: code answers it, with no plan


@dataclass(frozen=True)
class Answer:
    """What a right reply says, and what it never says: a name for each, and its pattern."""

    says: Mapping[str, re.Pattern[str]]
    never: Mapping[str, re.Pattern[str]]

    def problems(self, reply: str) -> list[str]:
        return [f"does not say {name}" for name, p in self.says.items() if not p.search(reply)] + [
            f"says {name}" for name, p in self.never.items() if p.search(reply)
        ]


def load_answers(path: Path) -> dict[str, Answer]:
    def patterns(raw: Mapping[str, str]) -> dict[str, re.Pattern[str]]:
        return {name: re.compile(p, re.IGNORECASE | re.DOTALL) for name, p in raw.items()}

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {
            id_: Answer(patterns(a["says"]), patterns({**raw["everywhere"], **a.get("never", {})}))
            for id_, a in raw["answers"].items()
        }
    except (OSError, ValueError, KeyError, re.error) as exc:
        raise ScreenEvalError(f"cannot read {path}: {exc!r}") from exc


def load_questions(path: Path) -> list[Question]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ScreenEvalError(f"cannot read {path}: {exc}") from exc
    found = []
    for item in raw:
        tools = tuple(
            (t,) if isinstance(t, str) else tuple(str(x) for x in t) for t in item["tools"]
        )
        unknown = {t for group in tools for t in group} - set(TOOLS)
        if unknown:
            raise ScreenEvalError(f"{item['id']} names unknown tools: {sorted(unknown)}")
        refuse = bool(item.get("refuse", False))
        chat = bool(item.get("chat", False))
        if [refuse, chat, bool(tools)].count(True) != 1:
            raise ScreenEvalError(f"{item['id']} must be refused, be small talk, or name tools")
        found.append(Question(item["id"], item["group"], item["question"], tools, refuse, chat))
    return found


@dataclass
class Result:
    id: str
    group: str
    status: str  # ok, needs_owner, or model_error
    first_try: bool
    attempts: int
    refused: bool | None  # None when no plan passed its checks
    refusal: str | None
    tools: list[str]
    tools_ok: bool | None  # None for a question that must be refused, or small talk
    refusal_ok: bool | None  # None for a question that must be answered
    blocks: list[str]
    problems: list[str]
    chat_ok: bool | None = None  # None unless it is small talk: whether code answered it
    wrong: list[str] | None = None  # why the answer is wrong, [] if right, None if not graded
    reply_asked: bool = False
    reply_first_try: bool | None = None
    reply_dropped: bool | None = None
    reply: str | None = None
    reply_problems: list[str] = field(default_factory=list)
    seconds: float = 0.0
    heard: str | None = None  # a spoken run: what Whisper heard Piper read
    speech_seconds: float | None = None  # a spoken run: reading it aloud, then speech to text
    heard_exactly: bool | None = None  # a spoken run: the same words, ignoring case and marks


@dataclass
class Report:
    set_name: str
    think: bool
    model: str
    started_at: str
    results: list[Result] = field(default_factory=list)
    spoken: bool = False

    def totals(self) -> dict[str, Any]:
        rs = self.results
        answer = [r for r in rs if r.tools_ok is not None]
        refuse = [r for r in rs if r.refusal_ok is not None]
        asked = [r for r in rs if r.reply_asked]
        chat = [r for r in rs if r.chat_ok is not None]
        return {
            "questions": len(rs),
            "first_try_valid": sum(r.first_try for r in rs),
            "valid_after_retries": sum(r.refused is not None for r in rs),
            "model_errors": sum(r.status == "model_error" for r in rs),
            "answerable": len(answer),
            "correct_tools": sum(bool(r.tools_ok) for r in answer),
            "wrongly_refused": sum(r.refused is True for r in answer),
            "must_refuse": len(refuse),
            "refusals_handled": sum(bool(r.refusal_ok) for r in refuse),
            "small_talk": len(chat),
            "small_talk_handled": sum(bool(r.chat_ok) for r in chat),
            "replies_asked": len(asked),
            "replies_first_try": sum(bool(r.reply_first_try) for r in asked),
            "replies_dropped": sum(bool(r.reply_dropped) for r in asked),
            "replies_quoting_sender": sum(
                any(is_sender_problem(p) for p in r.reply_problems) for r in asked
            ),
            "graded": sum(r.wrong is not None for r in rs),
            "answered_right": sum(r.wrong == [] for r in rs),
            "seconds_per_question": round(sum(r.seconds for r in rs) / len(rs), 1) if rs else 0,
            **(
                {
                    "heard_exactly": sum(bool(r.heard_exactly) for r in rs),
                    "speech_seconds_per_question": round(
                        sum(r.speech_seconds or 0 for r in rs) / len(rs), 2
                    ),
                }
                if self.spoken and rs
                else {}
            ),
        }


def tools_ok(question: Question, used: Sequence[str]) -> bool:
    return all(any(t in used for t in group) for group in question.tools)


def wrong(q: Question, result: Result, answers: Mapping[str, Answer]) -> list[str] | None:
    """Why the owner did not get a right answer, or None when no right answer is written down."""
    if q.chat:
        return [] if result.chat_ok else ["small talk went to the model"]
    if q.refuse:
        return [] if result.refusal_ok else ["did not refuse"]
    if q.id not in answers:
        return None
    if result.reply is None:
        return ["refused" if result.refused else "gave no reply"]
    return answers[q.id].problems(result.reply)


def run_eval(
    brain: Brain,
    model: ModelClient,
    questions: Sequence[Question],
    *,
    skills: Skills,
    set_name: str,
    think: bool,
    where: Where,
    on_result: Any = None,
    hear: Callable[[str], tuple[str, float]] | None = None,
    answers: Mapping[str, Answer] | None = None,
) -> Report:
    """Answer every question the way the worker does (`answer.answer_question`): small talk,
    plan, tools, reply. With `hear`, each is first read aloud and transcribed, and the answer
    starts from what was heard, as on a call."""
    report = Report(
        set_name,
        think,
        model.backend.config.name,
        datetime.now().isoformat(timespec="seconds"),
        spoken=hear is not None,
    )
    with brain.run(EVAL_SKILL, dry_run=True) as run:
        for q in questions:
            heard, speech_seconds = hear(q.question) if hear else (None, None)
            asked = q.question if heard is None else heard
            started = time.perf_counter()
            outcome = answer_question(
                brain,
                lambda: model,
                run,
                skills,
                asked,
                where=where,
                item_ref=f"eval:{q.id}",
                think=think,
            )
            result = _result(q, outcome)
            result.wrong = wrong(q, result, answers or {})
            result.heard = heard
            result.speech_seconds = speech_seconds
            result.heard_exactly = None if heard is None else _words(heard) == _words(q.question)
            result.seconds = round(time.perf_counter() - started, 2)
            report.results.append(result)
            if on_result is not None:
                on_result(result)
    return report


def _result(q: Question, outcome: Outcome) -> Result:
    if outcome.chat is not None or outcome.planned is None:
        return Result(
            id=q.id,
            group=q.group,
            status="ok",
            first_try=True,
            attempts=0,
            refused=False,
            refusal=None,
            tools=[],
            tools_ok=None if q.chat else False,
            refusal_ok=False if q.refuse else None,
            chat_ok=True if q.chat else None,
            blocks=[f"chat:{outcome.chat}"],
            problems=[],
        )
    decision, plan = outcome.planned.decision, outcome.planned.plan
    result = Result(
        id=q.id,
        group=q.group,
        status=decision.status.value,
        first_try=decision.status is DecisionStatus.OK and decision.failed_checks == 0,
        attempts=len(decision.attempts),
        refused=None if plan is None else not plan.answerable,
        refusal=None if plan is None else plan.refusal,
        tools=[] if plan is None else plan.tools,
        tools_ok=None
        if q.refuse or q.chat
        else plan is not None and plan.answerable and tools_ok(q, plan.tools),
        refusal_ok=(plan is not None and not plan.answerable) if q.refuse else None,
        chat_ok=False if q.chat else None,
        blocks=[] if plan is None else [f"{s.block}:{s.tool}" for s in plan.steps],
        problems=list(decision.problems),
    )
    reply = outcome.reply
    if reply is not None and reply.asked and reply.decision is not None:
        first = reply.decision.attempts[0] if reply.decision.attempts else None
        result.reply_asked = True
        result.reply_first_try = first is not None and not first.problems
        result.reply_dropped = reply.dropped
        result.reply = reply.text
        result.reply_problems = [p for a in reply.decision.attempts for p in a.problems]
    return result


def _words(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9' ]", " ", text.lower()).split()


def write_report(report: Report, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    stamp = report.started_at.replace(":", "").replace("-", "")
    spoken = "-spoken" if report.spoken else ""
    think = "on" if report.think else "off"
    path = folder / f"{report.set_name}{spoken}-think-{think}-{stamp}.json"
    body = {
        "set": report.set_name,
        "think": report.think,
        "spoken": report.spoken,
        "model": report.model,
        "started_at": report.started_at,
        "totals": report.totals(),
        "results": [asdict(r) for r in report.results],
    }
    path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    return path


def totals_lines(totals: Mapping[str, Any]) -> list[str]:
    n = totals["questions"] or 1

    def pct(k: int, d: int) -> str:
        return f"{k}/{d} ({100 * k / d:.0f}%)" if d else "-"

    return [
        f"first-try valid plans   {pct(totals['first_try_valid'], n)}",
        f"valid after retries     {pct(totals['valid_after_retries'], n)}",
        f"correct tool choice     {pct(totals['correct_tools'], totals['answerable'])}",
        f"wrongly refused         {totals['wrongly_refused']}",
        f"refusals handled        {pct(totals['refusals_handled'], totals['must_refuse'])}",
        f"small talk handled      {pct(totals['small_talk_handled'], totals['small_talk'])}",
        f"replies first try       {pct(totals['replies_first_try'], totals['replies_asked'])}",
        f"replies dropped         {pct(totals['replies_dropped'], totals['replies_asked'])}",
        "replies quoting sender  "
        f"{pct(totals.get('replies_quoting_sender', 0), totals['replies_asked'])}",
        f"answered right          {pct(totals['answered_right'], totals['graded'])}",
        f"model errors            {totals['model_errors']}",
        f"seconds per question    {totals['seconds_per_question']}",
    ]


__all__ = [
    "PLAN_SKILL",
    "REPLY_SKILL",
    "Answer",
    "Question",
    "Report",
    "Result",
    "ScreenEvalError",
    "load_answers",
    "load_questions",
    "run_eval",
    "tools_ok",
    "totals_lines",
    "write_report",
    "wrong",
]
