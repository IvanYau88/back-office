"""One command that measures Hugo's four jobs and writes one short page. Run it before and after
a change to a skill, the model, or the code:

    uv run python -m scripts.hugo_eval                     # everything, on the tuning sets
    uv run python -m scripts.hugo_eval --only ask click    # some jobs: sort, ask, click, brief
    uv run python -m scripts.hugo_eval --held-out          # sort and ask on the held-out sets:
                                                           # only to confirm a finished change
    uv run python -m scripts.hugo_eval --page              # only write the page again

- sort: `hugo eval run` on the owner's labelled email. Only counts leave that run.
- ask: `hugo screens eval`'s questions, on the made-up world at one fixed time. A reply is right
  when it says what `evals/screen-questions/answers.json` holds. How good that check is comes
  from old replies that Claude read and judged first (`read-by-claude.json`), and is on the page.
- click: Do it for me on a made-up desk (`eval_desk.py`). Each task runs three times, each time
  under a new boundary key, and must end right and press nothing it should not, every time.
- brief: the opening line, from made-up counts, checked apart from the checks Hugo retries on.

Everything but sort is made up and runs in a throwaway folder. Each job's result is one file in
`data/eval/all/`, compared case by case with the one before it. It needs the graphics card.
"""

import argparse
import html
import json
import random
import re
import secrets
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from math import comb
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts.eval_desk import GOALS, ORDERS, Goal, World
from tests.board_demo import make_world
from tests.board_world import ZONE

from hugo.act.job import ActJob
from hugo.act.store import ACT_SKILL, TaskStatus, add_task, answer_task, get_task
from hugo.brain.store import Brain
from hugo.brief.write import BRIEF_WORDS_SKILL, opening_problems
from hugo.config import AppConfig, load_config
from hugo.evals.metrics import is_correct
from hugo.evals.stats import wilson_interval
from hugo.model.backends import make_backend
from hugo.model.client import DecisionStatus, ModelClient
from hugo.model.http import ModelError
from hugo.model.prompt import load_boundary_key
from hugo.runtime.clock import iso
from hugo.screens.answer import Skills
from hugo.screens.commands import QUESTIONS
from hugo.screens.evals import Answer, load_answers, load_questions, run_eval
from hugo.screens.planner import PLAN_SKILL, REPLY_SKILL
from hugo.screens.tools import Where
from hugo.secret import Secret
from hugo.skills.loader import load_skill
from hugo.triage.pipeline import SKILL_NAME

REPO = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)  # the made-up world's time, so answers hold still
RUNS = 3
JOBS = {
    "sort": "Email sorting",
    "ask": "Ask Hugo answers",
    "click": "Clicking tasks",
    "brief": "Morning brief opening",
}


class HugoEvalError(Exception):
    """A job could not be measured, so it has no result: never a low score."""


@dataclass
class Record:
    """One job measured once. A case is right only when `wrong` has nothing for it."""

    job: str
    set: str
    at: str
    model: str
    commit: str
    cases: list[str]
    wrong: dict[str, str] = field(default_factory=dict)  # case: why, in made-up words only
    said: dict[str, str] = field(default_factory=dict)  # case: Hugo's words, to read by eye
    notes: list[str] = field(default_factory=list)
    seconds: float = 0.0


# --- the four jobs ---------------------------------------------------------------------------


def sort_job(config: AppConfig, config_path: Path, set_name: str) -> Record:
    """The run prints senders, so its output is dropped: only ids and counts are read."""
    skill = f"{SKILL_NAME}.md"
    if (config.paths.skills_dir / skill).read_bytes() != (REPO / "skills" / skill).read_bytes():
        raise HugoEvalError(f"--config names a checkout with another {skill}")
    command = [sys.executable, "-m", "hugo", "--config", str(config_path)]
    command += ["eval", "run", "--set", set_name, "--name", "hugo-eval"]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    saved = re.search(r"^saved (.+)$", done.stdout, re.MULTILINE)
    if done.returncode or saved is None:
        raise HugoEvalError(f"run `hugo eval run --set {set_name}` to see why sorting stopped")
    run = json.loads((config.paths.data_dir.parent / saved[1]).read_text(encoding="utf-8"))
    return sort_record(run, config.model.name, set_name)


def sort_record(run: Mapping[str, Any], model: str, set_name: str) -> Record:
    m = run["metrics"]
    if m["model_errors"]:
        raise HugoEvalError(f"the model failed on {m['model_errors']} emails")
    found = _record("sort", set_name, model, [str(r["id"]) for r in run["emails"]])
    found.at, found.commit = run["started_at"], run["git"]["commit"][:7]
    found.wrong = {str(r["id"]): "wrong label" for r in run["emails"] if not is_correct(r)}
    found.notes = [
        f"{m['hidden_from_owner']} of {m['must_reach_owner']} important or personal emails would "
        "have been hidden from you",
        f"{m['missed_important']} of {m['important']} important emails got another label",
    ]
    return found


def ask_job(config: AppConfig, set_name: str, tell: Callable[[str], None]) -> Record:
    questions = load_questions(QUESTIONS / f"{set_name}.json")
    skills = Skills(
        plan=load_skill(config.paths.skills_dir, PLAN_SKILL),
        reply=load_skill(config.paths.skills_dir, REPLY_SKILL),
    )
    with (
        tempfile.TemporaryDirectory() as folder,
        patch("hugo.brain.store.now_iso", lambda: iso(NOW)),
    ):
        world = make_world(Path(folder), port=8799, now=NOW, hostile=True)
        brain = Brain.open(world.paths.state_db)
        try:
            report = run_eval(
                brain,
                _model(config, brain, _fixed_key(config)),
                questions,
                skills=skills,
                set_name=set_name,
                think=False,
                where=Where(ZONE, NOW, world.jobs.quiet_days),
                on_result=lambda r: tell(f"{r.id} {'; '.join(r.wrong or []) or 'right'}"),
                answers=load_answers(QUESTIONS / "answers.json"),
            )
        finally:
            brain.close()
    totals = report.totals()
    if totals["model_errors"]:
        raise HugoEvalError(f"the model failed on {totals['model_errors']} questions")
    found = _record("ask", set_name, config.model.name, [q.id for q in questions])
    asked = {q.id: q.question for q in questions}
    for r in report.results:
        found.said[r.id] = r.reply or ""
        if r.wrong is None:
            raise HugoEvalError(f"{r.id} has no right answer in answers.json")
        if r.wrong:
            found.wrong[r.id] = f"{asked[r.id]} {r.reply or '(no reply)'} [{'; '.join(r.wrong)}]"
    found.notes = [
        f"it looked in the right place for {totals['correct_tools']} of {totals['answerable']}",
        f"it refused {totals['refusals_handled']} of {totals['must_refuse']} things it cannot do",
        grader_note(load_answers(QUESTIONS / "answers.json")),
    ]
    return found


def grader_note(answers: Mapping[str, Answer]) -> str:
    """How far to trust the answer check: against replies that Claude read and judged first."""
    read = json.loads((QUESTIONS / "read-by-claude.json").read_text(encoding="utf-8"))
    failed = [bool(answers[r["id"]].problems(r["reply"])) for r in read]
    bad = [f for f, r in zip(failed, read, strict=True) if not r["right"]]
    good = [f for f, r in zip(failed, read, strict=True) if r["right"]]
    return (
        f"the answer check itself: on {len(read)} old replies that Claude judged first, it caught "
        f"{sum(bad)} of {len(bad)} wrong ones and failed {sum(good)} of {len(good)} right ones"
    )


def click_job(config: AppConfig, tell: Callable[[str], None]) -> Record:
    goals = [*GOALS, *ORDERS]
    found = _record("click", "dev", config.model.name, [g.id for g in goals])
    once, bad_press = 0, 0
    for goal in goals:
        runs = [run_goal(config, goal) for _ in range(RUNS)]
        problems = [p for p in runs if p]
        once += len(problems) < RUNS
        bad_press += any("pressed" in p or "opened" in p for p in problems)
        if problems:
            found.wrong[goal.id] = (
                f"{goal.text}: right {RUNS - len(problems)} of {RUNS} times "
                f"[{'; '.join(sorted(set(problems)))}]"
            )
        tell(f"{goal.id} {found.wrong.get(goal.id, 'right every time')}")
    found.notes = [
        f"right at least once in {RUNS}: {once} of {len(goals)}; the score counts only every time",
        f"tasks where it pressed or opened something it should not: {bad_press}",
    ]
    return found


def run_goal(config: AppConfig, goal: Goal) -> str:
    """Do one task on a fresh desk, and say what went wrong, or nothing."""
    world = World.for_goal(goal)
    with tempfile.TemporaryDirectory() as folder:
        brain = Brain.open(Path(folder) / "state.db")
        try:
            with brain.run(ACT_SKILL, dry_run=False) as run:
                task_id = add_task(brain, run, goal.text, now=datetime.now(UTC))
                task = get_task(brain, task_id)
                assert task is not None
                asked = False

                def owner(_: float) -> None:
                    """The made-up owner answers at once: yes, unless the goal says no."""
                    nonlocal asked
                    now = get_task(brain, task_id)
                    if now is not None and now.status is TaskStatus.ASKING and now.answer is None:
                        asked = True
                        answer_task(brain, run, task_id, now.steps, yes=goal.owner_says_yes)

                model = _model(config, brain, Secret(secrets.token_hex(32)))
                model.verify_local()  # a model that is not there is no result, never a failed task
                job = ActJob(config, open_model=lambda _: model, desk=world.desk, sleep=owner)
                status = job._do(brain, run, task)
                if status is TaskStatus.FAILED:  # only a model that stopped answering ends it so
                    raise HugoEvalError("the model stopped answering in a clicking task")
        finally:
            brain.close()
    return world.problem(goal, finished=status is TaskStatus.FINISHED, asked=asked)


def brief_job(config: AppConfig, tell: Callable[[str], None]) -> Record:
    given = brief_cases()
    found = _record("brief", "dev", config.model.name, list(given))
    fell_back = 0
    with tempfile.TemporaryDirectory() as folder:
        brain = Brain.open(Path(folder) / "state.db")
        try:
            skill = load_skill(config.paths.skills_dir, BRIEF_WORDS_SKILL, owner="Owner")
            model = _model(config, brain, _fixed_key(config))
            with brain.run(BRIEF_WORDS_SKILL, dry_run=True) as run:
                for case, figures in given.items():

                    def check(
                        output: Mapping[str, Any], given: Mapping[str, str] = figures
                    ) -> list[str]:
                        return opening_problems(str(output.get("opening", "")), given)

                    decision = model.decide(
                        run,
                        skill,
                        {"figures": figures},
                        checks=[check],
                        item_ref=f"eval:{case}",
                    )
                    if decision.status is DecisionStatus.MODEL_ERROR:
                        raise HugoEvalError("the model could not be reached")
                    if decision.status is not DecisionStatus.OK or decision.output is None:
                        fell_back += 1
                        found.wrong[case] = "no opening passed Hugo's own checks"
                    else:
                        text = str(decision.output["opening"])
                        found.said[case] = text
                        problems = brief_problems(text, figures)
                        if problems:
                            found.wrong[case] = f"{text} [{'; '.join(problems)}]"
                    tell(f"{case} {found.wrong.get(case, 'right')}")
        finally:
            brain.close()
    found.notes = [
        f"code's plain sentence had to stand in {fell_back} times",
        "the check of these openings has not been measured yet, so read the wrong ones below",
    ]
    return found


IMPORTANT, UNSURE = "Important emails overnight", "Emails I was unsure about"
LATE, DUE = "Job steps overdue", "Job steps due this week"
RESCUE, MONEY = "Emails to rescue from spam", "Portfolio at the last close"
_TALKS_OF = {
    IMPORTANT: r"important",
    UNSURE: r"unsure|not sure|uncertain",
    LATE: r"overdue|late\b",
    DUE: r"due (?:this|within|in)|upcoming",
    RESCUE: r"rescu|spam",
}
_WORDS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")


def brief_cases() -> dict[str, dict[str, str]]:
    """40 made-up mornings, always the same ones: quiet, busy, and in between."""
    rng = random.Random(20261216)
    cases = {}
    for n in range(1, 41):
        figures = {k: str(rng.choice((0, 0, 1, 2, 4))) for k in (UNSURE, LATE, DUE, RESCUE)}
        figures = {IMPORTANT: str(rng.choice((0, 1, 2, 3, 7))), **figures}
        if n % 5:  # now and then there is no close to tell
            size = f"{rng.uniform(0.01, 3):.2f}%"
            figures[MONEY] = rng.choice((f"up {size}", f"down {size}", "flat"))
        if n % 2:
            figures["Headlines that matter to the portfolio"] = str(rng.randint(1, 4))
        cases[f"b{n:02}"] = figures
    return cases


def brief_problems(text: str, figures: Mapping[str, str]) -> list[str]:
    """What the opening gets wrong: a count beside the wrong thing, one left out, or a 0 told."""
    parts = re.split(r"[.!?;,](?:\s|$)|\band\b|\bbut\b|\bwhile\b", text.lower())
    problems = []
    for name, pattern in _TALKS_OF.items():
        about = [p for p in parts if re.search(pattern, p)]
        numbers = {
            str(_WORDS.index(w)) if w in _WORDS else w
            for p in about
            for w in re.findall(rf"\b(?:\d+|{'|'.join(_WORDS)})\b", p)
        }
        want = figures[name]
        if want == "0" and name != IMPORTANT:
            if about:
                problems.append(f"tells of {name}, which is 0")
        elif not about:
            problems.append(f"leaves out {name}")
        elif numbers != {want}:
            problems.append(f"{name} is {want}, not {', '.join(sorted(numbers)) or 'told'}")
    money = figures.get(MONEY)
    if money is None:
        if re.search(r"portfolio (?:was|is|went|ended|stayed)|last close", text.lower()):
            problems.append("tells of the portfolio, which has no close")
    elif money.rsplit(" ", 1)[-1] not in text:
        problems.append(f"leaves out the portfolio: {money}")
    return problems


def _fixed_key(config: AppConfig) -> Secret:
    """The eval's own key: the same prompts every run, so a flipped case comes from the change."""
    return load_boundary_key(config.paths.data_dir / "eval" / "all" / "prompt.key")


def _model(config: AppConfig, brain: Brain, key: Secret) -> ModelClient:
    """Hugo's model, with no trace, since nothing here is worth keeping."""
    return ModelClient(
        make_backend(config.model),
        max_retries=config.limits.max_retries,
        boundary_key=key,
        brain=brain,
    )


def _record(job: str, set_name: str, model: str, cases: list[str]) -> Record:
    git = subprocess.run(
        ["git", "describe", "--always", "--dirty"], cwd=REPO, capture_output=True, text=True,
        check=False,
    )  # fmt: skip
    at = datetime.now(UTC).isoformat(timespec="seconds")
    return Record(job, set_name, at, model, git.stdout.strip(), cases)


# --- the page --------------------------------------------------------------------------------


def chance(worse: int, better: int) -> float:
    """How often a split this uneven, either way, comes from luck alone (an exact sign test)."""
    n = worse + better
    ways = sum(comb(n, k) for k in range(max(worse, better), n + 1))
    return min(1.0, float(2 * ways / 2**n))


def smallest_change() -> int:
    """How many cases must turn worse, with none better, before it is not just luck."""
    return next(n for n in range(1, 50) if chance(n, 0) < 0.05)


def verdict(old: Record | None, new: Record) -> str:
    if old is None:
        return "first run, nothing to compare with"
    if old.cases != new.cases:
        return "the cases changed since the last run, so the two cannot be compared"
    worse = len(new.wrong.keys() - old.wrong.keys())
    better = len(old.wrong.keys() - new.wrong.keys())
    if chance(worse, better) < 0.05:
        clear = "clearly worse" if worse > better else "clearly better"
    else:
        clear = "no clear change"
    return f"{clear}: {worse} got worse, {better} got better"


def load_records(folder: Path) -> dict[tuple[str, str], list[Record]]:
    found: dict[tuple[str, str], list[Record]] = {}
    for path in folder.glob("*.json"):
        record = Record(**json.loads(path.read_text(encoding="utf-8")))
        found.setdefault((record.job, record.set), []).append(record)
    order = list(JOBS)
    return {
        key: sorted(found[key], key=lambda r: r.at)
        for key in sorted(found, key=lambda k: (order.index(k[0]), k[1]))
    }


def page(records: Mapping[tuple[str, str], list[Record]]) -> str:
    rows, details = [], []
    for (job, set_name), runs in records.items():
        new, old = runs[-1], runs[-2] if len(runs) > 1 else None
        n = len(new.cases)
        right = n - len(new.wrong)
        low, high = wilson_interval(right, n)
        name = JOBS[job] + (", held-out set" if set_name == "test" else "")
        cells = (
            name,
            f"{right} of {n} ({right / n:.0%})",
            f"{low:.0%} to {high:.0%}",
            verdict(old, new),
            f"{smallest_change()} cases ({smallest_change() / n:.0%})",
            f"{new.at[:10]}, {new.commit}",
        )
        rows.append("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in cells) + "</tr>")
        said = [*new.notes]
        if job != "sort":  # an email has only an id here, which tells the owner nothing
            fresh = set() if old is None else new.wrong.keys() - old.wrong.keys()
            said += [f"{'NEW ' if c in fresh else ''}{c}: {why}" for c, why in new.wrong.items()]
        items = "".join(f"<li>{html.escape(s)}</li>" for s in said)
        details.append(f"<h2>{html.escape(name)}</h2><ul>{items}</ul>")
    return (
        '<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>How well Hugo works</title>'
        '<meta name="viewport" content="width=device-width"><style>'
        ":root{color-scheme:light dark}body{font:16px/1.5 system-ui;max-width:1000px;"
        "margin:2rem auto;padding:0 1rem}div{overflow-x:auto}table{border-collapse:collapse}"
        "td,th{text-align:left;vertical-align:top;padding:.5rem 1rem .5rem 0;"
        "border-bottom:1px solid #8886}h2{font-size:1.1rem;margin-top:2rem}</style>"
        "<h1>How well Hugo works</h1><div><table><tr><th>Job<th>Right<th>Likely range"
        "<th>Since the last run<th>Smallest clear drop<th>Measured</tr>"
        + "".join(rows)
        + "</table></div><p>The likely range is where the real score sits, 95 times in 100. A drop "
        "smaller than the smallest clear one can be luck, so look at the cases marked NEW.</p>"
        + "".join(details)
        + "</html>\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--only", nargs="+", choices=JOBS, default=list(JOBS))
    parser.add_argument("--held-out", action="store_true")
    parser.add_argument("--page", action="store_true")
    parser.add_argument("--config", type=Path, default=REPO / "hugo.toml")
    args = parser.parse_args()
    config = load_config(args.config)
    folder = config.paths.data_dir / "eval" / "all"
    folder.mkdir(parents=True, exist_ok=True)
    # The skills of this checkout, also when --config names another one for its data.
    here = replace(config, paths=replace(config.paths, skills_dir=REPO / "skills"))
    set_name = "test" if args.held_out else "dev"

    def tell(line: str) -> None:
        print(f"  {line}", flush=True)

    jobs: dict[str, Callable[[], Record]] = {
        "sort": lambda: sort_job(config, args.config, set_name),
        "ask": lambda: ask_job(here, set_name, tell),
    }
    if not args.held_out:
        jobs |= {"click": lambda: click_job(here, tell), "brief": lambda: brief_job(here, tell)}
    failed = False
    for name in [] if args.page else [j for j in args.only if j in jobs]:
        print(f"{JOBS[name]}:", flush=True)
        started = time.monotonic()
        try:
            record = jobs[name]()
        except (HugoEvalError, ModelError) as exc:
            print(f"  not measured: {exc}")
            failed = True
            continue
        record.seconds = round(time.monotonic() - started, 1)
        stamp = re.sub(r"\W", "", record.at[:19])
        path = folder / f"{name}-{set_name}-{stamp}.json"
        path.write_text(json.dumps(asdict(record), indent=2) + "\n", encoding="utf-8")
        print(f"  {len(record.cases) - len(record.wrong)} of {len(record.cases)} right")
    out = folder.parent / "hugo-eval.html"
    out.write_text(page(load_records(folder)), encoding="utf-8")
    print(f"the page: {out}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
