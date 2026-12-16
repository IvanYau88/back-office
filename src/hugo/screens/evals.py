"""Measure the screen planner on a written question set: `hugo screens eval`.

A set is a JSON list in `evals/screen-questions/`: dev to tune on, and test, held out, to run
once. Each question names the tools a correct plan must use (an inner list means any one of
them), or says it must be refused. With `--db`, the tools run on that file and a plan with a
summary block writes its summary, so the summary checks are measured too: give it a throwaway
copy of a made-up world, never the real `state.db`.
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
from hugo.screens.catalog import TOOLS
from hugo.screens.planner import (
    PLAN_SKILL,
    SUMMARY_SKILL,
    plan_question,
    summarise,
    summary_problems,
)
from hugo.screens.tools import Where, run_tools
from hugo.skills.loader import Skill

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
        if refuse == bool(tools):
            raise ScreenEvalError(f"{item['id']} must either be refused or name tools")
        found.append(Question(item["id"], item["group"], item["question"], tools, refuse))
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
    tools_ok: bool | None  # None for a question that must be refused
    refusal_ok: bool | None  # None for a question that must be answered
    blocks: list[str]
    problems: list[str]
    summary_asked: bool = False
    summary_first_try: bool | None = None
    summary_dropped: bool | None = None
    summary: str | None = None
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
        asked = [r for r in rs if r.summary_asked]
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
            "summaries_asked": len(asked),
            "summaries_first_try": sum(bool(r.summary_first_try) for r in asked),
            "summaries_dropped": sum(bool(r.summary_dropped) for r in asked),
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


def run_eval(
    brain: Brain,
    model: ModelClient,
    questions: Sequence[Question],
    *,
    plan_skill: Skill,
    summary_skill: Skill,
    set_name: str,
    think: bool,
    where: Where | None,
    on_result: Any = None,
    hear: Callable[[str], tuple[str, float]] | None = None,
) -> Report:
    """Plan every question. With `hear`, each is first read aloud and transcribed, and the
    planner sees what was heard, as on a call."""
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
            planned = plan_question(
                model, run, plan_skill, asked, item_ref=f"eval:{q.id}", think=think
            )
            decision, plan = planned.decision, planned.plan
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
                if q.refuse
                else plan is not None and plan.answerable and tools_ok(q, plan.tools),
                refusal_ok=(plan is not None and not plan.answerable) if q.refuse else None,
                blocks=[] if plan is None else [f"{s.block}:{s.tool}" for s in plan.steps],
                problems=list(decision.problems),
                heard=heard,
                speech_seconds=speech_seconds,
                heard_exactly=None if heard is None else _words(heard) == _words(q.question),
            )
            if plan is not None and where is not None:
                summary_steps = [i for i, s in enumerate(plan.steps) if s.block == "summary"]
                if summary_steps:
                    data = run_tools(brain, plan, where)[summary_steps[0]]
                    made = summarise(
                        model,
                        run,
                        summary_skill,
                        asked,
                        data,
                        item_ref=f"eval:{q.id}:summary",
                        think=think,
                    )
                    result.summary_asked = made.asked
                    if made.asked and made.decision is not None:
                        first = made.decision.attempts[0] if made.decision.attempts else None
                        result.summary_first_try = first is not None and not first.problems
                        result.summary_dropped = made.dropped
                        result.summary = made.text
            result.seconds = round(time.perf_counter() - started, 2)
            report.results.append(result)
            if on_result is not None:
                on_result(result)
    return report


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
        f"summaries first try     {pct(totals['summaries_first_try'], totals['summaries_asked'])}",
        f"summaries dropped       {pct(totals['summaries_dropped'], totals['summaries_asked'])}",
        f"model errors            {totals['model_errors']}",
        f"seconds per question    {totals['seconds_per_question']}",
    ]


__all__ = [
    "PLAN_SKILL",
    "SUMMARY_SKILL",
    "Question",
    "Report",
    "Result",
    "ScreenEvalError",
    "load_questions",
    "run_eval",
    "summary_problems",
    "tools_ok",
    "totals_lines",
    "write_report",
]
