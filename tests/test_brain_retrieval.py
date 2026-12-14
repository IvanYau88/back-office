from pathlib import Path

import pytest

from hugo.brain.retrieval import recall
from hugo.brain.store import Actor, Brain, Run
from hugo.skills.loader import Skill, load_skill
from tests.skill_fakes import skill_text, write_skill

SENDER = "lee@clinic.example"


@pytest.fixture
def brain(tmp_path: Path) -> Brain:
    return Brain.open(tmp_path / "state.db")


@pytest.fixture
def run(brain: Brain) -> Run:
    return brain.start_run("cli", dry_run=False)


def skill(tmp_path: Path, memory: str = '["sender", "domain", "skill", "general"]') -> Skill:
    write_skill(tmp_path / "skills", "sorter", skill_text("sorter", memory=memory))
    return load_skill(tmp_path / "skills", "sorter")


def promoted(brain: Brain, run: Run, statement: str, scope: str, **rule: object) -> int:
    lesson_id = brain.add_candidate_lesson(
        run,
        statement,
        scope=scope,
        produced_by="test",
        run_ids=[run.id],
        rule=dict(rule) if rule else None,
    )
    brain.promote_lesson(run, lesson_id, approved_by=Actor.OWNER)
    return lesson_id


def test_a_skill_without_memory_gets_none(tmp_path: Path, brain: Brain, run: Run) -> None:
    brain.state_fact(run, "A general fact.")
    result = recall(brain, skill(tmp_path, memory="[]"), sender=SENDER)
    assert not result.needed
    assert result.reason == "the skill uses no memory"
    assert result.prompt_lines() == []


def test_nothing_matching_means_memory_is_not_needed(
    tmp_path: Path, brain: Brain, run: Run
) -> None:
    brain.state_fact(run, "Mail from the school is important.", scope="domain:school.example")
    result = recall(brain, skill(tmp_path), sender=SENDER)
    assert not result.needed
    assert result.reason == "nothing promoted or approved matches"
    assert result.scopes == (
        "sender:lee@clinic.example",
        "domain:clinic.example",
        "skill:sorter",
        "general",
    )


def test_only_promoted_lessons_and_approved_facts_are_returned(
    tmp_path: Path, brain: Brain, run: Run
) -> None:
    kept = brain.state_fact(run, "Lee is my doctor.", scope=f"sender:{SENDER}")
    proposed = brain.propose_fact(run, "Lee sends bills.", scope=f"sender:{SENDER}")
    retired = brain.state_fact(run, "Old fact.", scope=f"sender:{SENDER}")
    brain.retire_fact(run, retired)
    brain.add_candidate_lesson(
        run, "Candidate only.", scope=f"sender:{SENDER}", produced_by="t", run_ids=[run.id]
    )
    lesson = promoted(brain, run, "Treat the clinic as important.", "domain:clinic.example")
    result = recall(brain, skill(tmp_path), sender=SENDER)
    assert result.needed
    assert [f.id for f in result.facts] == [kept]
    assert [g.id for g in result.guidance] == [lesson]
    assert proposed not in [f.id for f in result.facts]
    assert result.prompt_lines() == [
        "Fact: Lee is my doctor.",
        "Lesson: Treat the clinic as important.",
    ]


def test_another_senders_memory_never_leaks_in(tmp_path: Path, brain: Brain, run: Run) -> None:
    brain.state_fact(run, "About someone else.", scope="sender:other@clinic.example")
    promoted(brain, run, "About another domain.", "domain:shop.example")
    result = recall(brain, skill(tmp_path), sender=SENDER)
    assert not result.needed


def test_a_skill_sees_only_the_scope_kinds_it_lists(tmp_path: Path, brain: Brain, run: Run) -> None:
    brain.state_fact(run, "About Lee.", scope=f"sender:{SENDER}")
    general = brain.state_fact(run, "I live in Canada.")
    result = recall(brain, skill(tmp_path, memory='["general"]'), sender=SENDER)
    assert result.scopes == ("general",)
    assert [f.id for f in result.facts] == [general]


def test_without_a_sender_there_is_no_sender_or_domain_memory(
    tmp_path: Path, brain: Brain, run: Run
) -> None:
    brain.state_fact(run, "About Lee.", scope=f"sender:{SENDER}")
    result = recall(brain, skill(tmp_path))
    assert result.scopes == ("skill:sorter", "general")
    assert not result.needed


def test_an_unusable_sender_address_gets_no_sender_memory(
    tmp_path: Path, brain: Brain, run: Run
) -> None:
    result = recall(brain, skill(tmp_path), sender="not an address")
    assert result.scopes == ("skill:sorter", "general")


def test_rule_lessons_go_to_code_never_to_the_prompt(
    tmp_path: Path, brain: Brain, run: Run
) -> None:
    rule = promoted(
        brain, run, "Lee is important.", f"sender:{SENDER}", type="sender_label", label="important"
    )
    result = recall(brain, skill(tmp_path), sender=SENDER)
    assert result.needed
    assert [r.id for r in result.rules] == [rule]
    assert result.prompt_lines() == []


def test_most_specific_memory_comes_first(tmp_path: Path, brain: Brain, run: Run) -> None:
    general = brain.state_fact(run, "General.")
    domain = brain.state_fact(run, "Domain.", scope="domain:clinic.example")
    sender = brain.state_fact(run, "Sender.", scope=f"sender:{SENDER}")
    by_skill = brain.state_fact(run, "Skill.", scope="skill:sorter")
    result = recall(brain, skill(tmp_path), sender=SENDER)
    assert [f.id for f in result.facts] == [sender, domain, by_skill, general]


def test_prompt_memory_is_capped_by_count_and_characters(
    tmp_path: Path, brain: Brain, run: Run
) -> None:
    for index in range(5):
        brain.state_fact(run, f"Fact number {index}.")
    result = recall(brain, skill(tmp_path), max_items=3)
    assert len(result.facts) == 3
    assert result.dropped == 2
    result = recall(brain, skill(tmp_path), max_chars=30)
    assert len(result.facts) == 2
    assert result.dropped == 3


def test_the_trace_holds_ids_and_scopes_never_text(tmp_path: Path, brain: Brain, run: Run) -> None:
    fact = brain.state_fact(run, "Private detail about my health.")
    trace = recall(brain, skill(tmp_path)).trace()
    assert trace["facts"] == [fact]
    assert "health" not in repr(trace)
