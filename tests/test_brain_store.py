import json
import sqlite3
from pathlib import Path

import pytest

from hugo.brain.db import BrainError
from hugo.brain.scopes import ScopeError
from hugo.brain.store import (
    Actor,
    Brain,
    FactStatus,
    LessonKind,
    LessonStatus,
    LogKind,
    RunStatus,
    UnsafeLogDataError,
)
from hugo.secret import Secret


@pytest.fixture
def brain(tmp_path: Path) -> Brain:
    return Brain.open(tmp_path / "state.db")


def log_rows(brain: Brain) -> list[sqlite3.Row]:
    return brain.conn.execute("SELECT * FROM raw_log ORDER BY id").fetchall()


def test_a_run_is_logged_from_start_to_finish(brain: Brain) -> None:
    with brain.run("yahoo-triage", dry_run=True) as run:
        brain.log(run, LogKind.DECISION, Actor.HUGO, item_ref="m:1", data={"label": "promo"})
    row = brain.conn.execute("SELECT * FROM runs").fetchone()
    assert (row["id"], row["skill"], row["dry_run"], row["status"]) == (
        run.id,
        "yahoo-triage",
        1,
        "done",
    )
    assert row["finished_at"] is not None
    kinds = [(r["kind"], r["actor"], r["item_ref"]) for r in log_rows(brain)]
    assert kinds == [
        ("run_started", "code", None),
        ("decision", "hugo", "m:1"),
        ("run_finished", "code", None),
    ]
    assert json.loads(log_rows(brain)[1]["data"]) == {"label": "promo"}


def test_a_run_that_raises_is_marked_failed_and_the_error_goes_on(brain: Brain) -> None:
    with pytest.raises(KeyError), brain.run("yahoo-triage", dry_run=True):
        raise KeyError("boom")
    assert brain.conn.execute("SELECT status FROM runs").fetchone()[0] == "failed"
    finished = json.loads(log_rows(brain)[-1]["data"])
    assert finished == {"status": "failed", "error": "KeyError"}


def test_after_run_is_called_once_the_run_is_committed(tmp_path: Path) -> None:
    seen: list[str] = []

    def after(brain: Brain) -> None:
        seen.append(brain.conn.execute("SELECT status FROM runs").fetchone()[0])

    brain = Brain.open(tmp_path / "state.db", after_run=after)
    with brain.run("cli", dry_run=False):
        assert seen == []
    assert seen == ["done"]


def test_run_start_and_finish_cannot_be_logged_by_hand(brain: Brain) -> None:
    run = brain.start_run("cli", dry_run=False)
    with pytest.raises(BrainError):
        brain.log(run, LogKind.RUN_FINISHED, Actor.CODE)
    with pytest.raises(BrainError):
        brain.finish_run(run, RunStatus.RUNNING)


@pytest.mark.parametrize(
    "data",
    [
        {"body": "short"},
        {"Content": "short"},
        {"nested": {"password": "x"}},
        {"items": [{"html": "<p>"}]},
        {"note": "x" * 201},
        {"secret_value": Secret("hunter2")},
        {"when": object()},
        {1: "key that is not text"},
    ],
)
def test_log_data_that_could_hold_a_body_or_a_credential_is_refused(
    brain: Brain, data: dict[object, object]
) -> None:
    run = brain.start_run("cli", dry_run=False)
    before = len(log_rows(brain))
    with pytest.raises(UnsafeLogDataError):
        brain.log(run, LogKind.ACTION, Actor.CODE, data=data)  # type: ignore[arg-type]
    assert len(log_rows(brain)) == before


def test_log_data_has_a_total_size_cap(brain: Brain) -> None:
    run = brain.start_run("cli", dry_run=False)
    with pytest.raises(UnsafeLogDataError, match="bytes"):
        brain.log(run, LogKind.ACTION, Actor.CODE, data={f"k{i}": "x" * 150 for i in range(40)})


def test_an_item_reference_is_one_short_line(brain: Brain) -> None:
    run = brain.start_run("cli", dry_run=False)
    with pytest.raises(UnsafeLogDataError):
        brain.log(run, LogKind.ACTION, Actor.CODE, item_ref="m:1\nSubject: hi")


def test_the_owner_states_a_fact_and_it_is_approved_and_logged(brain: Brain) -> None:
    with brain.run("cli", dry_run=False) as run:
        fact_id = brain.state_fact(run, "  My  dentist is   Dr Lee. ", scope="General")
    (fact,) = brain.facts()
    assert (fact.id, fact.statement, fact.scope, fact.source, fact.status) == (
        fact_id,
        "My dentist is Dr Lee.",
        "general",
        "owner",
        FactStatus.APPROVED,
    )
    change = log_rows(brain)[1]
    assert (change["kind"], change["actor"], change["item_ref"]) == (
        "memory_change",
        "owner",
        f"fact:{fact_id}",
    )


def test_a_fact_hugo_proposes_waits_for_approval(brain: Brain) -> None:
    with brain.run("yahoo-triage", dry_run=True) as run:
        fact_id = brain.propose_fact(run, "The school sends mail from school.example.")
    assert brain.facts() == []
    assert [f.status for f in brain.facts(statuses=(FactStatus.PROPOSED,))] == ["proposed"]
    with brain.run("cli", dry_run=False) as run:
        brain.approve_fact(run, fact_id)
        with pytest.raises(BrainError, match="not proposed"):
            brain.approve_fact(run, fact_id)
    assert [f.id for f in brain.facts()] == [fact_id]


def test_a_retired_fact_is_no_longer_used(brain: Brain) -> None:
    with brain.run("cli", dry_run=False) as run:
        fact_id = brain.state_fact(run, "I bank with Example Bank.")
        brain.retire_fact(run, fact_id)
        with pytest.raises(BrainError, match="already retired"):
            brain.retire_fact(run, fact_id)
    assert brain.facts() == []
    assert brain.facts_in(["general"]) == []


@pytest.mark.parametrize("statement", ["", "   ", "x" * 501])
def test_a_fact_must_be_one_short_line(brain: Brain, statement: str) -> None:
    run = brain.start_run("cli", dry_run=False)
    with pytest.raises(BrainError):
        brain.state_fact(run, statement)


def test_a_fact_needs_a_valid_scope(brain: Brain) -> None:
    run = brain.start_run("cli", dry_run=False)
    with pytest.raises(ScopeError):
        brain.state_fact(run, "A fact.", scope="everyone")


def test_a_candidate_lesson_keeps_its_provenance(brain: Brain) -> None:
    first = brain.start_run("yahoo-triage", dry_run=True)
    second = brain.start_run("yahoo-triage", dry_run=True)
    with brain.run("learn", dry_run=False) as run:
        lesson_id = brain.add_candidate_lesson(
            run,
            "Mail from Lee is important.",
            scope="sender:lee@clinic.example",
            produced_by="learn:corrections",
            run_ids=[second.id, first.id, first.id],
            rule={"type": "sender_label", "label": "important"},
        )
    (lesson,) = brain.lessons()
    assert lesson.id == lesson_id
    assert lesson.status is LessonStatus.CANDIDATE
    assert lesson.kind is LessonKind.RULE
    assert lesson.rule == {"type": "sender_label", "label": "important"}
    assert lesson.produced_by == "learn:corrections"
    assert lesson.run_ids == (first.id, second.id)  # in the order the runs happened
    assert lesson.fired_count == 0


def test_a_lesson_needs_the_runs_behind_it(brain: Brain) -> None:
    run = brain.start_run("learn", dry_run=False)
    with pytest.raises(BrainError, match="run ids"):
        brain.add_candidate_lesson(run, "A lesson.", scope="general", produced_by="x", run_ids=[])


def test_a_failed_lesson_write_leaves_nothing_behind(brain: Brain) -> None:
    run = brain.start_run("learn", dry_run=False)
    before = len(log_rows(brain))
    with pytest.raises(sqlite3.IntegrityError):
        brain.add_candidate_lesson(
            run, "A lesson.", scope="general", produced_by="x", run_ids=["run-that-never-was"]
        )
    assert brain.lessons() == []
    assert len(log_rows(brain)) == before


def test_a_rule_that_could_hold_a_body_is_refused(brain: Brain) -> None:
    run = brain.start_run("learn", dry_run=False)
    with pytest.raises(UnsafeLogDataError):
        brain.add_candidate_lesson(
            run,
            "A lesson.",
            scope="general",
            produced_by="x",
            run_ids=[run.id],
            rule={"body": "Dear Sam"},
        )


def test_only_the_owner_promotes_and_only_a_candidate(brain: Brain) -> None:
    run = brain.start_run("learn", dry_run=False)
    lesson_id = brain.add_candidate_lesson(
        run, "A lesson.", scope="general", produced_by="x", run_ids=[run.id]
    )
    for actor in (Actor.HUGO, Actor.CODE):
        with pytest.raises(BrainError, match="only the owner"):
            brain.promote_lesson(run, lesson_id, approved_by=actor)
    assert brain.lessons(statuses=(LessonStatus.PROMOTED,)) == []
    brain.promote_lesson(run, lesson_id, approved_by=Actor.OWNER)
    (lesson,) = brain.lessons(statuses=(LessonStatus.PROMOTED,))
    assert lesson.promoted_at is not None
    with pytest.raises(BrainError, match="not a candidate"):
        brain.promote_lesson(run, lesson_id, approved_by=Actor.OWNER)


def test_firing_counts_and_logs_only_promoted_lessons(brain: Brain) -> None:
    run = brain.start_run("learn", dry_run=False)
    lesson_id = brain.add_candidate_lesson(
        run, "A lesson.", scope="general", produced_by="x", run_ids=[run.id]
    )
    with pytest.raises(BrainError, match="not promoted"):
        brain.record_fired(run, [lesson_id], item_ref="m:1")
    brain.promote_lesson(run, lesson_id, approved_by=Actor.OWNER)
    brain.record_fired(run, [lesson_id, lesson_id], item_ref="m:1")
    brain.record_fired(run, [lesson_id], item_ref="m:2")
    (lesson,) = brain.lessons()
    assert lesson.fired_count == 2
    assert lesson.last_fired_at is not None
    fired = [r for r in log_rows(brain) if r["kind"] == "lesson_fired"]
    assert [(r["item_ref"], json.loads(r["data"])) for r in fired] == [
        ("m:1", {"lesson": lesson_id}),
        ("m:2", {"lesson": lesson_id}),
    ]


def test_episodes_are_short_dated_lines_with_valid_scopes(brain: Brain) -> None:
    with brain.run("yahoo-triage", dry_run=True) as run:
        brain.add_episode(
            run,
            "rescue",
            "The owner rescued mail from lee@clinic.example",
            scopes=["sender:Lee@Clinic.Example"],
            at="2026-12-01T09:00:00Z",
        )
        brain.add_episode(run, "run", "Triage labelled 40 emails")
        with pytest.raises(BrainError):
            brain.add_episode(run, "run", "two\nlines")
        with pytest.raises(ScopeError):
            brain.add_episode(run, "run", "A line", scopes=["nobody"])
    episodes = brain.episodes()
    assert [e.summary for e in episodes] == [
        "Triage labelled 40 emails",
        "The owner rescued mail from lee@clinic.example",
    ]
    assert episodes[1].scopes == ("sender:lee@clinic.example",)


def test_adding_an_episode_is_logged(brain: Brain) -> None:
    with brain.run("yahoo-triage", dry_run=True) as run:
        episode_id = brain.add_episode(run, "correction", "The owner moved mail back to the inbox")
    change = log_rows(brain)[1]
    assert (change["kind"], change["item_ref"]) == ("memory_change", f"episode:{episode_id}")
    assert json.loads(change["data"]) == {"change": "episode_added", "kind": "correction"}


# --- the owner's profile ---------------------------------------------------------------------


def test_the_owner_profile_is_empty_until_set_and_says_the_owner(brain: Brain) -> None:
    profile = brain.owner()
    assert (profile.display_name, profile.mail_address, profile.updated_at) == (None, None, None)
    assert profile.label == "the owner"


def test_setting_the_owner_profile_logs_which_fields_never_their_values(brain: Brain) -> None:
    with brain.run("setup", dry_run=False) as run:
        brain.set_owner(run, display_name="  Sam   Rivera ", mail_address=" Sam@Mail.Example ")
    profile = brain.owner()
    assert (profile.display_name, profile.mail_address) == ("Sam Rivera", "sam@mail.example")
    assert profile.label == "Sam Rivera"
    change = log_rows(brain)[1]
    assert (change["kind"], change["actor"], change["item_ref"]) == (
        "memory_change",
        "owner",
        "owner",
    )
    assert json.loads(change["data"]) == {
        "change": "owner_profile_set",
        "display_name": True,
        "mail_address": True,
    }
    logged = " ".join(row["data"] for row in log_rows(brain)).lower()
    assert "sam" not in logged
    with brain.run("setup", dry_run=False) as run:
        brain.set_owner(run, display_name=None, mail_address="sam@mail.example")
    assert brain.owner().label == "the owner"


@pytest.mark.parametrize(
    "name",
    ["", "   ", "x" * 61, "Sam\N{ZERO WIDTH SPACE}", "Sam\x07", "{owner}", "<b>Sam</b>"],
)
def test_a_name_that_cannot_be_shown_safely_is_refused(brain: Brain, name: str) -> None:
    with brain.run("setup", dry_run=False) as run, pytest.raises(BrainError):
        brain.set_owner(run, display_name=name, mail_address=None)
    assert brain.owner().display_name is None


@pytest.mark.parametrize("address", ["sam", "sam@", "@mail.example", "sam @mail.example"])
def test_an_address_that_is_not_one_is_refused(brain: Brain, address: str) -> None:
    with brain.run("setup", dry_run=False) as run, pytest.raises(BrainError):
        brain.set_owner(run, display_name="Sam", mail_address=address)
