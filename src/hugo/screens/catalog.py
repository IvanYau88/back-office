"""The blocks and tools a screen plan may name, and the code checks every plan must pass.

The model designs the screen; code fills in every fact. A plan names blocks, a layout, and for
each block one tool and its arguments. It holds no value of its own: the schema allows no
field that could carry one, and a text argument must be words the owner wrote in the question.
This module never imports the model, so the board can use it.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from hugo.jobsearch.store import OPEN_STAGES, STAGES

MAX_QUESTION = 200
# The triage labels, as `triage.signals.LABELS` has them (a test keeps the two equal): that
# module imports the model, and the board, which imports this one, never may.
LABELS = (
    "important",
    "personal",
    "receipts_bills",
    "newsletter",
    "notification",
    "social",
    "promo",
    "cold_outreach",
    "spam",
)
MAX_BLOCKS = 4


class Shape(StrEnum):
    """The kinds of data a tool can return, and a block can draw."""

    STATS = "stats"  # a few labelled figures
    COUNTS = "counts"  # labelled amounts, in order
    ROWS = "rows"  # a table
    SERIES = "series"  # values by day
    ITEMS = "items"  # dated lines


@dataclass(frozen=True)
class BlockSpec:
    name: str
    shows: str
    shapes: frozenset[Shape]


@dataclass(frozen=True)
class Arg:
    name: str
    kind: str  # "enum", "text", or "int"
    help: str
    choices: tuple[str, ...] = ()
    low: int = 0
    high: int = 0


@dataclass(frozen=True)
class ToolSpec:
    name: str
    gives: str
    shapes: frozenset[Shape]
    args: tuple[str, ...] = ()


BLOCKS: dict[str, BlockSpec] = {
    b.name: b
    for b in (
        BlockSpec("stat_tiles", "a row of labelled figures", frozenset({Shape.STATS})),
        BlockSpec("table", "rows and columns", frozenset({Shape.ROWS})),
        BlockSpec("line_chart", "a value over time", frozenset({Shape.SERIES})),
        BlockSpec("bar_chart", "amounts as bars", frozenset({Shape.COUNTS})),
        BlockSpec("stacked_bar", "parts of one whole as one bar", frozenset({Shape.COUNTS})),
        BlockSpec("item_list", "dated lines, newest first", frozenset({Shape.ITEMS})),
        BlockSpec("pipeline", "stages in order with a count each", frozenset({Shape.COUNTS})),
        BlockSpec("comparison", "two to four figures side by side", frozenset({Shape.STATS})),
    )
}

LAYOUTS = ("stack", "grid")
WAITING_CHOICES = ("rescue", "label", "stuck", "move", "follow_up")
STAGE_CHOICES = (*(s for s in STAGES if s in OPEN_STAGES), "ended")
LABEL_CHOICES = (*LABELS, "needs_owner")

ARGS: dict[str, Arg] = {
    a.name: a
    for a in (
        Arg("label", "enum", "one triage label, or needs_owner", choices=LABEL_CHOICES),
        Arg("sender", "text", "a sender's name or address, as the question writes it"),
        Arg("account", "text", "an account name, as the question writes it"),
        Arg("note", "text", "a person, project, or plan in the notes, as the question writes it"),
        Arg("ticker", "text", "a ticker symbol, as the question writes it"),
        Arg(
            "waiting_for",
            "enum",
            "one kind of thing that waits: an email to rescue from spam, an email to label "
            "because Hugo was unsure, one of Hugo's own stuck jobs, a move to approve, or a job "
            "application to follow up",
            choices=WAITING_CHOICES,
        ),
        Arg("stage", "enum", "an application stage", choices=STAGE_CHOICES),
        Arg("days", "int", "how many days back", low=1, high=3650),
        Arg("limit", "int", "the most rows to show", low=1, high=25),
    )
}

TOOLS: dict[str, ToolSpec] = {
    t.name: t
    for t in (
        ToolSpec(
            "sort_counts",
            "the last mail sort: emails sorted, sent to the owner, moved, and the count per label",
            frozenset({Shape.STATS, Shape.COUNTS}),
        ),
        ToolSpec(
            "emails",
            "emails Hugo decided, newest first: date, sender, subject, label, "
            "and a count per label",
            frozenset({Shape.ROWS, Shape.ITEMS, Shape.COUNTS, Shape.STATS}),
            ("label", "sender", "days", "limit"),
        ),
        ToolSpec(
            "waiting",
            "what waits on the owner, most pressing first, and a count of each kind: emails to "
            "rescue from spam, emails to label, Hugo's stuck jobs, moves to approve, and job "
            "applications to follow up",
            frozenset({Shape.ITEMS, Shape.COUNTS, Shape.STATS}),
            ("waiting_for", "limit"),
        ),
        ToolSpec(
            "notes",
            "the owner's own notes on people, projects, and plans, newest line first: what is "
            "known about someone or something, and what was planned or agreed",
            frozenset({Shape.ITEMS, Shape.COUNTS, Shape.STATS}),
            ("note", "limit"),
        ),
        ToolSpec(
            "runtime_status",
            "Hugo's own state: the worker, running and queued jobs, the next sort, "
            "unseen notifications",
            frozenset({Shape.STATS}),
        ),
        ToolSpec(
            "applications",
            "job applications: company, role, stage, last news, next step, and a count per stage",
            frozenset({Shape.ROWS, Shape.ITEMS, Shape.COUNTS, Shape.STATS}),
            ("stage", "limit"),
        ),
        ToolSpec(
            "holdings",
            "holdings and cash by account, with values at the newest close",
            frozenset({Shape.ROWS, Shape.COUNTS, Shape.STATS}),
            ("account",),
        ),
        ToolSpec(
            "value_history",
            "the portfolio's value by day",
            frozenset({Shape.SERIES, Shape.STATS}),
            ("days",),
        ),
        ToolSpec(
            "metrics",
            "the newest portfolio metrics: CAGR, volatility, Sharpe, drawdown, beta and more",
            frozenset({Shape.STATS, Shape.ROWS}),
        ),
        ToolSpec(
            "screen_matches",
            "funds and stocks the newest screen found, by rule",
            frozenset({Shape.ROWS, Shape.ITEMS, Shape.COUNTS}),
            ("limit",),
        ),
        ToolSpec(
            "headlines",
            "recent market and holding headlines, newest first",
            frozenset({Shape.ITEMS, Shape.ROWS}),
            ("ticker", "limit"),
        ),
    )
}


class Refusal(StrEnum):
    ACTION = "action"  # the owner asked Hugo to do something, not to show something
    NO_DATA = "no_data"  # Hugo keeps no data that answers it
    UNCLEAR = "unclear"  # too vague to plan


REFUSALS = tuple(r.value for r in Refusal)

# What Ask Hugo says it can answer, when it cannot answer the question asked.
CAN_ANSWER = (
    "What needs me today?",
    "What's my latest email?",
    "How did last night's sort go?",
    "Show my job applications by stage",
    "How is my portfolio doing this year?",
    "Any headlines about my holdings?",
)


def plan_schema() -> dict[str, Any]:
    """The output schema of the planner skill, made from the catalog."""
    args = {
        a.name: (
            {"type": "string", "enum": list(a.choices)}
            if a.kind == "enum"
            else {"type": "integer", "minimum": a.low, "maximum": a.high}
            if a.kind == "int"
            else {"type": "string", "minLength": 1, "maxLength": 60}
        )
        for a in ARGS.values()
    }
    return {
        "type": "object",
        "properties": {
            "answerable": {"type": "boolean"},
            "refusal": {"type": "string", "enum": ["none", *REFUSALS]},
            "layout": {"type": "string", "enum": list(LAYOUTS)},
            "blocks": {
                "type": "array",
                "maxItems": MAX_BLOCKS,
                "items": {
                    "type": "object",
                    "properties": {
                        "block": {"type": "string", "enum": list(BLOCKS)},
                        "tool": {"type": "string", "enum": list(TOOLS)},
                        "args": {
                            "type": "object",
                            "properties": args,
                            "additionalProperties": False,
                        },
                    },
                    "required": ["block", "tool", "args"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["answerable", "refusal", "layout", "blocks"],
        "additionalProperties": False,
    }


@dataclass(frozen=True)
class Step:
    block: str
    tool: str
    args: Mapping[str, str | int] = field(default_factory=dict)


@dataclass(frozen=True)
class Plan:
    answerable: bool
    refusal: str  # "none" when answerable
    layout: str
    steps: tuple[Step, ...]

    @property
    def tools(self) -> list[str]:
        return sorted({s.tool for s in self.steps})

    def as_json(self) -> dict[str, Any]:
        return {
            "answerable": self.answerable,
            "refusal": self.refusal,
            "layout": self.layout,
            "blocks": [
                {"block": s.block, "tool": s.tool, "args": dict(s.args)} for s in self.steps
            ],
        }


_SPACE = re.compile(r"\s+")


def _words(text: str) -> str:
    return _SPACE.sub(" ", text.casefold()).strip()


def plan_problems(output: Mapping[str, Any], question: str) -> list[str]:
    """Every reason a schema-valid plan may not run, worded for the model's retry."""
    blocks = output.get("blocks")
    if not isinstance(blocks, list):
        return ["blocks must be a list"]
    if output.get("answerable") is not True:
        problems = []
        if output.get("refusal") not in REFUSALS:
            problems.append(f"a refused plan names its refusal: one of {', '.join(REFUSALS)}")
        if blocks:
            problems.append("a refused plan has no blocks")
        return problems
    problems = []
    if output.get("refusal") != "none":
        problems.append('an answerable plan has refusal "none"')
    if not blocks:
        problems.append(f"an answerable plan has 1 to {MAX_BLOCKS} blocks")
    if output.get("layout") not in LAYOUTS:
        problems.append(f"layout is one of {', '.join(LAYOUTS)}")
    asked = _words(question)
    seen: set[str] = set()
    for n, item in enumerate(blocks, 1):
        problems.extend(f"block {n}: {p}" for p in _block_problems(item, asked))
        key = repr(item)
        if key in seen:
            problems.append(f"block {n} repeats an earlier block")
        seen.add(key)
    return problems


def _block_problems(item: object, asked: str) -> list[str]:
    if not isinstance(item, Mapping):
        return ["it must be an object"]
    block, tool = item.get("block"), item.get("tool")
    spec, tool_spec = BLOCKS.get(str(block)), TOOLS.get(str(tool))
    problems = []
    if spec is None:
        problems.append(f"{block!r} is not a block; use one of {', '.join(BLOCKS)}")
    if tool_spec is None:
        problems.append(f"{tool!r} is not a tool; use one of {', '.join(TOOLS)}")
    if spec is None or tool_spec is None:
        return problems
    if not spec.shapes & tool_spec.shapes:
        fits = [b for b, s in BLOCKS.items() if s.shapes & tool_spec.shapes]
        problems.append(f"{tool} cannot fill a {block}; use one of {', '.join(fits)}")
    args = item.get("args")
    if not isinstance(args, Mapping):
        return [*problems, "args must be an object"]
    for key, value in args.items():
        problem = _arg_problem(tool_spec, str(key), value, asked)
        if problem:
            problems.append(problem)
    return problems


def _arg_problem(tool: ToolSpec, key: str, value: object, asked: str) -> str | None:
    arg = ARGS.get(key)
    if arg is None:
        return f"{key!r} is not an argument"
    if key not in tool.args:
        return f"{tool.name} takes {', '.join(tool.args) or 'no arguments'}, not {key}"
    if arg.kind == "int":
        whole = isinstance(value, int) and not isinstance(value, bool)
        fits = whole and arg.low <= int(str(value)) <= arg.high
        return None if fits else f"{key} must be a whole number from {arg.low} to {arg.high}"
    if not isinstance(value, str):
        return f"{key} must be text"
    if arg.kind == "enum":
        return None if value in arg.choices else f"{key} must be one of {', '.join(arg.choices)}"
    quoted = bool(value.strip()) and _words(value) in asked
    return None if quoted else f"{key} {value!r} is not in the question; copy it or leave it out"


def parse_plan(output: Mapping[str, Any]) -> Plan:
    """A checked plan as a `Plan`. Call it only after `plan_problems` found nothing."""
    steps = tuple(
        Step(
            block=str(b["block"]),
            tool=str(b["tool"]),
            args={str(k): v for k, v in dict(b["args"]).items()},
        )
        for b in output["blocks"]
    )
    answerable = output["answerable"] is True
    return Plan(
        answerable=answerable,
        refusal="none" if answerable else str(output["refusal"]),
        layout=str(output.get("layout", "stack")),
        steps=steps if answerable else (),
    )


def check_question(text: str) -> str:
    """The question as stored: one line, trimmed, at most `MAX_QUESTION` characters."""
    line = _SPACE.sub(" ", text).strip()
    if not line:
        raise ValueError("ask a question")
    if len(line) > MAX_QUESTION:
        raise ValueError(f"a question is at most {MAX_QUESTION} characters")
    return line


__all__ = [
    "ARGS",
    "BLOCKS",
    "CAN_ANSWER",
    "LAYOUTS",
    "MAX_BLOCKS",
    "MAX_QUESTION",
    "REFUSALS",
    "TOOLS",
    "Arg",
    "BlockSpec",
    "Plan",
    "Refusal",
    "Shape",
    "Step",
    "ToolSpec",
    "check_question",
    "parse_plan",
    "plan_problems",
    "plan_schema",
]
