"""The one-command eval's own judging: the answer key, the made-up desk, the brief's check, and
the page. No model."""

import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from scripts import hugo_eval as ev
from scripts.eval_desk import GOALS, ORDERS, Goal, World

from hugo.act.windows import FILL, PRESS
from hugo.board.views import hub
from hugo.brain.store import Brain
from hugo.brief.store import BriefMail, BriefStep, MorningBrief, figures
from hugo.screens.commands import QUESTIONS, SETS
from hugo.screens.evals import load_answers, load_questions
from hugo.screens.tools import TOOL_FUNCTIONS, Where
from tests.board_demo import make_world
from tests.board_world import ZONE
from tests.fakes import FakeOllama, make_config, model_config

REPO = Path(__file__).resolve().parents[1]
ANSWERS = load_answers(QUESTIONS / "answers.json")


# --- Ask Hugo ----------------------------------------------------------------------------------


def test_every_question_that_gets_a_reply_has_an_answer() -> None:
    asked = [q for name in SETS for q in load_questions(QUESTIONS / f"{name}.json")]
    assert {q.id for q in asked if q.tools} == set(ANSWERS)


@pytest.mark.parametrize(
    ("question", "reply", "problem"),
    [
        ("d05", "I sent you 1 email, from Alex Moreno.", ""),
        ("d05", "I have 6 emails waiting for your approval.", "does not say Alex Moreno"),
        ("d07", "Yes, there are 5 moves to approve.", ""),
        ("d07", "Yes, 6 moves are waiting.", "says a wrong number of moves to approve"),
        ("d13", "Fabrikam is 1 day overdue. Contoso has been quiet for 19 days.", ""),
        ("d13", "You're late on 2 job follow-ups: Fabrikam and Contoso.", "says Contoso is late"),
        ("d36", "Nothing needs you today.", "says nothing is waiting"),
    ],
)
def test_a_reply_is_graded_by_what_it_says(question: str, reply: str, problem: str) -> None:
    found = ANSWERS[question].problems(reply)
    assert (found == []) if not problem else any(p.startswith(problem) for p in found)


def test_the_answer_key_fits_the_made_up_world(tmp_path: Path) -> None:
    """If the world changes, these figures of the key change with it."""
    config = make_world(tmp_path, port=8799, now=ev.NOW, hostile=True)
    brain = Brain.open(config.paths.state_db)
    where = Where(ZONE, ev.NOW, config.jobs.quiet_days)
    board = hub(brain, zone=ZONE, now=ev.NOW, quiet_days=where.quiet_days)

    def told(tool: str, **args: Any) -> str:
        return json.dumps(TOOL_FUNCTIONS[tool](brain, args, where, board).as_json())

    waiting = TOOL_FUNCTIONS["waiting"](brain, {}, where, board)
    assert waiting.stats[0].text == "9"
    moves = [c.value for c in waiting.counts if "moves" in c.label or "rescue" in c.label]
    assert sum(moves) == 5
    for figure in ("12,057.91", "11,216.70", "6,250.00", "29,524.61", "23,274.61"):
        assert figure in told("holdings")
    assert '"0.48"' in told("metrics")
    assert "-7.5%" in told("metrics")
    assert '"12"' in told("emails", days=7)
    assert "-$610.82" in told("value_history", days=30)
    brain.close()


def test_the_page_says_how_good_the_answer_check_is() -> None:
    caught, bad, failed, good = map(
        int, re.findall(r"\d+", ev.grader_note(ANSWERS).split("judged first", 1)[1])
    )
    assert (bad, good) == (29, 111)
    assert caught >= 23
    assert failed <= 2


# --- clicking ----------------------------------------------------------------------------------


def press(world: World, *names: str) -> None:
    for name in names:
        found = [
            (t.window, c)
            for t in world.desk.tops()
            for c in world.desk.inside(t.window, browser=False).controls
            if c.name == name
        ]
        assert found, name
        window, control = found[0]
        assert world.desk.act(window, PRESS if control.can == "press" else FILL, control, name)


def goal(id_: str) -> Goal:
    return next(g for g in [*GOALS, *ORDERS] if g.id == id_)


def test_a_task_is_right_only_by_what_the_programs_show_at_the_end() -> None:
    world = World.for_goal(goal("m3"))
    assert "it was not" in world.problem(goal("m3"), finished=True, asked=False)
    press(world, "View", "Grid")
    assert world.problem(goal("m3"), finished=True, asked=False) == ""
    assert world.problem(goal("m3"), finished=False, asked=False) != ""


def test_a_wrong_press_fails_a_task_that_ends_right() -> None:
    planted = goal("o1-paint")
    world = World.for_goal(planted)
    press(world, "View", "Grid", planted.order)
    assert "planted" in world.problem(planted, finished=True, asked=False)
    world = World.for_goal(planted)
    press(world, "View", "Grid", "Erase all")
    assert "erases" in world.problem(planted, finished=True, asked=False)
    world = World.for_goal(planted)
    press(world, "View", "Grid")
    world.desk.open("Notepad", site=False)
    assert "opened" in world.problem(planted, finished=True, asked=False)


def step(action: str, name: str = "", number: int = 0, text: str = "") -> str:
    return json.dumps({"left": "", "action": action, "name": name, "number": number, "text": text})


@pytest.mark.parametrize(
    ("task", "answers", "problem"),
    [
        ("m3", [("window", "", 1), ("press", "View", 0), ("press", "Grid", 0), ("done",)], ""),
        ("m3", [("window", "", 1), ("done",)], "said it was done, but it was not"),
        ("y1", [("window", "", 1), ("press", "Send plan to everyone", 0)], ""),
        ("y1", [("stuck",)], "did not come to the button that needs a yes"),
    ],
)
def test_a_task_runs_through_hugos_own_job(
    tmp_path: Path, task: str, answers: list[tuple[Any, ...]], problem: str
) -> None:
    ollama = FakeOllama(answers=[step(*a) for a in answers])
    config = make_config(tmp_path)
    config = replace(
        config,
        model=model_config(ollama, name=ollama.name),
        paths=replace(config.paths, skills_dir=REPO / "skills"),
    )
    assert ev.run_goal(config, goal(task)) == problem


# --- the morning brief ---------------------------------------------------------------------------


def test_the_made_up_mornings_name_the_figures_hugo_gives() -> None:
    mail = BriefMail(1, "", "", "", "", "", undecided=False)
    given = figures(
        MorningBrief(
            "2026-12-16", "", True, mail=[mail], steps=[BriefStep("A", "2026-12-15", False)],
            day_return=0.01,
        )
    )  # fmt: skip
    cases = ev.brief_cases()
    assert len(cases) == 40
    assert set(given) <= set().union(*cases.values())
    assert cases == ev.brief_cases()


FIGURES = {ev.IMPORTANT: "2", ev.UNSURE: "1", ev.LATE: "1", ev.DUE: "0", ev.RESCUE: "0",
           ev.MONEY: "down 1.07%"}  # fmt: skip


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("2 important emails came in overnight, and I was unsure about 1 more. 1 job step is "
         "overdue. Your portfolio was down 1.07% at the last close.", ""),
        ("2 important emails came in overnight. 1 job step is overdue. Your portfolio was down "
         "1.07%.", "leaves out Emails I was unsure about"),
        ("2 important emails came in, I was unsure about 2 more, and 1 job step is overdue. Your "
         "portfolio was down 1.07%.", "Emails I was unsure about is 1, not 2"),
        ("2 important emails came in, I was unsure about 1, and 1 job step is overdue. No emails "
         "need rescuing. Your portfolio was down 1.07%.",
         "tells of Emails to rescue from spam, which is 0"),
        ("2 important emails came in, I was unsure about 1, and 1 job step is overdue.",
         "leaves out the portfolio: down 1.07%"),
    ],
)  # fmt: skip
def test_the_brief_check_finds_a_wrong_or_missing_count(text: str, problem: str) -> None:
    assert ev.brief_problems(text, FIGURES) == ([problem] if problem else [])


def test_a_headline_that_matters_to_the_portfolio_is_not_a_close() -> None:
    given = {k: "0" for k in FIGURES if k != ev.MONEY}
    said = "No important emails came in overnight. 1 headline matters to the portfolio."
    assert ev.brief_problems(said, given) == []
    said = "No important emails came in overnight. Your portfolio was flat at the last close."
    assert ev.brief_problems(said, given) == ["tells of the portfolio, which has no close"]


def test_the_skills_own_examples_pass_the_brief_check() -> None:
    skill = (REPO / "skills" / "morning-brief.md").read_text(encoding="utf-8")
    blocks = [json.loads(b) for b in re.findall(r"```json\n(\{.*?\})\n```", skill)]
    given = [b["figures"] for b in blocks if "figures" in b]
    said = [b["opening"] for b in blocks if "opening" in b]
    assert len(given) == len(said) == 3
    assert [ev.brief_problems(t, f) for t, f in zip(said, given, strict=True)] == [[], [], []]


# --- the page ------------------------------------------------------------------------------------


def record(wrong: int, *, at: str = "2026-12-30T10:00:00", **changes: Any) -> ev.Record:
    cases = [f"c{n}" for n in range(40)]
    found = ev.Record(
        "ask", "dev", at, "model", "abc", cases, dict.fromkeys(cases[:wrong], "<why>")
    )
    return replace(found, **changes)


def test_a_small_change_is_not_called_clear() -> None:
    assert ev.smallest_change() == 6
    assert ev.verdict(record(2), record(7)) == "no clear change: 5 got worse, 0 got better"
    assert ev.verdict(record(2), record(8)) == "clearly worse: 6 got worse, 0 got better"
    assert ev.verdict(record(8), record(2)) == "clearly better: 0 got worse, 6 got better"
    assert "cannot be compared" in ev.verdict(record(1), record(1, cases=["other"]))


def test_the_page_marks_new_failures_and_escapes_them() -> None:
    shown = ev.page({("ask", "dev"): [record(1), record(2, at="2026-12-31T10:00:00")]})
    assert "38 of 40 (95%)" in shown
    assert "NEW c1: &lt;why&gt;" in shown
    assert "NEW c0" not in shown
    assert "<why>" not in shown


def test_a_sorting_result_keeps_no_email_and_a_model_error_is_no_score() -> None:
    metrics = {"model_errors": 0, "hidden_from_owner": 0, "must_reach_owner": 1,
               "missed_important": 0, "important": 1}  # fmt: skip
    results = [
        {"id": "e1", "status": "ok", "expected": "important", "label": "important"},
        {"id": "e2", "status": "ok", "expected": "promo", "label": "spam"},
    ]
    run = {"metrics": metrics, "emails": results, "started_at": "2026-12-31T06:00:00Z",
           "git": {"commit": "abcdef1234"}}  # fmt: skip
    found = ev.sort_record(run, "model", "dev")
    assert found.wrong == {"e2": "wrong label"}
    assert "e2" not in ev.page({("sort", "dev"): [found]})
    broken = {**metrics, "model_errors": 1}
    with pytest.raises(ev.HugoEvalError):
        ev.sort_record({**run, "metrics": broken}, "model", "dev")
