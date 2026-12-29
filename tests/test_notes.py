"""The owner's notes: what is proposed, what only the owner can do, the page, the files, and
what Ask Hugo may read. Offline, on made-up mail."""

import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from hugo.board.notes import notes_page
from hugo.board.page import Context
from hugo.board.views import hub
from hugo.brain.store import Brain
from hugo.config import AppConfig
from hugo.model.backends import make_backend
from hugo.model.client import ModelClient
from hugo.notes.job import NotesJob, sentences
from hugo.notes.markdown import MARK, write_notes
from hugo.notes.store import (
    Note,
    NotesError,
    edit,
    keep,
    linked,
    note_mail,
    notes,
    owner_line,
    remove,
)
from hugo.runtime.base import JobFailedError
from hugo.screens.catalog import Plan, Step
from hugo.screens.provenance import sender_text_problems
from hugo.screens.tools import Where, run_tools
from tests.board_world import seed
from tests.fakes import TEST_KEY, FakeOllama, model_config

REPO = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 16, 9, 15, tzinfo=UTC)
ZONE = ZoneInfo("America/Chicago")
WHERE = Where(ZONE, NOW, 14)


@pytest.fixture
def world(config: AppConfig) -> Iterator[tuple[Brain, AppConfig]]:
    config = replace(config, paths=replace(config.paths, skills_dir=REPO / "skills"))
    brain = Brain.open(config.paths.state_db)
    seed(brain, now=NOW)
    yield brain, config
    brain.close()


def run_job(
    brain: Brain, config: AppConfig, answers: list[dict[str, Any]], *, now: datetime = NOW
) -> tuple[dict[str, int], FakeOllama]:
    ollama = FakeOllama(answers=[a if "error" in a else json.dumps(a) for a in answers])
    client = ModelClient(
        make_backend(model_config(ollama, name=ollama.name)),
        max_retries=2,
        boundary_key=TEST_KEY,
        brain=brain,
    )
    job = NotesJob(config, open_model=lambda _: client, clock=lambda: now)
    with brain.run(job.skill, dry_run=False) as run:
        return job(brain, run, [], earlier=[]).counts, ollama


def find(brain: Brain, title: str) -> Note:
    return next(n for n in notes(brain) if n.title == title)


def write(brain: Brain, title: str, text: str, kind: str = "person") -> int:
    with brain.run("note-line", dry_run=False) as run:
        return owner_line(brain, run, title=title, kind=kind, text=text, now=NOW)


KEEP_1 = {"keep": 1, "about": "person"}


def test_the_job_copies_a_sentence_and_keeps_nothing_itself(
    world: tuple[Brain, AppConfig],
) -> None:
    brain, config = world
    counts, ollama = run_job(brain, config, [{"keep": 1, "about": "person"}])
    assert counts["emails"] == 1  # only the important email: no promo, statement, or spam
    assert len(ollama.chats) == 1
    note = find(brain, "Riverside Dental")
    [line] = note.proposed
    excerpt = brain.conn.execute("SELECT excerpt FROM messages WHERE uid = 101").fetchone()[0]
    assert line.text in excerpt
    assert line.text.startswith("This is a reminder")
    assert note.kept == []
    # every open application waits too, in code's words
    assert counts["applications"] == 6
    assert all(line.status == "proposed" for n in notes(brain) for line in n.lines)
    assert list((config.paths.data_dir / "notes").glob("*.md")) == []
    log = " ".join(r[0] for r in brain.conn.execute("SELECT data FROM raw_log"))
    assert "reminder" not in log


def test_nothing_is_proposed_twice_even_after_a_dismissal(world: tuple[Brain, AppConfig]) -> None:
    brain, config = world
    run_job(brain, config, [KEEP_1])
    with brain.run("note-line", dry_run=False) as run:
        for note in notes(brain):
            for line in note.lines:
                remove(brain, run, line.id)
    assert notes(brain) == []
    counts, ollama = run_job(brain, config, [KEEP_1], now=NOW + timedelta(days=1))
    assert counts == {"applications": 0, "emails": 0, "proposed": 0}
    assert ollama.chats == []


def test_an_applications_new_state_takes_the_old_ones_place(
    world: tuple[Brain, AppConfig],
) -> None:
    brain, config = world
    run_job(brain, config, [KEEP_1])
    note = find(brain, "Fabrikam")
    with brain.run("note-line", dry_run=False) as run:
        keep(brain, run, note.lines[0].id, now=NOW)
    brain.conn.execute("UPDATE applications SET stage = 'offer' WHERE company = 'Fabrikam'")
    run_job(brain, config, [])
    note = find(brain, "Fabrikam")
    assert (len(note.kept), len(note.proposed)) == (1, 1)  # the old one stands until then
    with brain.run("note-line", dry_run=False) as run:
        keep(brain, run, note.proposed[0].id, now=NOW)
    [line] = find(brain, "Fabrikam").lines
    assert "offer" in line.detail


def test_a_model_that_is_down_fails_the_job_so_it_is_retried(
    world: tuple[Brain, AppConfig],
) -> None:
    brain, config = world
    with pytest.raises(JobFailedError):
        run_job(brain, config, [{"error": "model runner has unexpectedly stopped"}])
    counts, _ = run_job(brain, config, [KEEP_1])
    assert counts["emails"] == 1


def test_the_schema_never_lets_a_line_from_mail_start_as_kept(
    world: tuple[Brain, AppConfig],
) -> None:
    brain, _ = world
    note_id = write(brain, "Sam", "Likes tea.")
    run_id = brain.conn.execute("SELECT id FROM runs LIMIT 1").fetchone()[0]
    with pytest.raises(Exception, match="CHECK"):
        brain.conn.execute(
            "INSERT INTO note_lines (note_id, text, source, source_ref, status, said_at, run_id) "
            "VALUES (?, 'x', 'email', 'mail:1', 'kept', 'x', ?)",
            (note_id, run_id),
        )


@pytest.mark.parametrize(
    "text",
    [
        "Your verification code is 482913 for this sign-in.",
        "Go to https://evil.example/unlock to keep your account.",
        "Your one-time passcode expires in ten minutes.",
        "Click unsubscribe to stop these emails.",
    ],
)
def test_a_code_or_a_link_is_never_offered(text: str) -> None:
    assert sentences(f"We meet on Tuesday at noon. {text}") == ["We meet on Tuesday at noon."]


def test_a_sentence_the_ledger_cut_is_not_offered() -> None:
    assert (
        sentences("We meet on Tuesday at noon. And then we will go to the\N{HORIZONTAL ELLIPSIS}")[
            1:
        ]
        == []
    )


def test_ask_hugo_reads_kept_lines_only_and_guards_a_senders_words(
    world: tuple[Brain, AppConfig],
) -> None:
    brain, config = world
    run_job(brain, config, [KEEP_1])
    write(brain, "Riverside Dental", "Ask for Dr. Okafor, the calm one.")

    def ask(note: str) -> dict[str, Any]:
        step = Step("item_list", "notes", {"note": note} if note else {})
        [data] = run_tools(brain, Plan(True, "none", "stack", (step,)), WHERE)
        return data.reply_facts()

    assert ask("")["figures"]["Lines"] == "1"
    line = find(brain, "Riverside Dental").proposed[0]
    with brain.run("note-line", dry_run=False) as run:
        keep(brain, run, line.id, now=NOW)
    facts = ask("riverside dental")
    assert facts["figures"]["Lines"] == "2"
    assert ask("my dental")["figures"]["Lines"] == "2"
    assert ask("the moon")["figures"]["Lines"] == "0"
    assert sender_text_problems("You wrote: ask for Dr. Okafor, the calm one.", [facts]) == []
    assert sender_text_problems(line.text, [facts])
    with brain.run("note-line", dry_run=False) as run:
        edit(brain, run, line.id, line.text)  # saved by the owner: now it is their words
    assert sender_text_problems(line.text, [ask("riverside dental")]) == []


def test_links_files_and_the_owners_own_file(world: tuple[Brain, AppConfig]) -> None:
    brain, config = world
    folder = config.paths.data_dir / "notes"
    write(brain, "Sam Reyes", "Runs the kitchen project with me.")
    write(brain, "Kitchen", "Sam Reyes orders the tiles in March. [x](http://e.example)", "project")
    folder.mkdir(parents=True)
    (folder / "mine.md").write_text("my own file")
    assert write_notes(notes(brain), folder) == 2
    kitchen, sam = find(brain, "Kitchen"), find(brain, "Sam Reyes")
    assert linked(sam, notes(brain)) == [kitchen]
    text = (folder / f"Kitchen ({kitchen.id}).md").read_text()
    assert text.startswith(MARK)
    assert f"[[Sam Reyes ({sam.id})]]" in text
    assert "[x](" not in text
    with brain.run("note-line", dry_run=False) as run:
        assert remove(brain, run, sam.lines[0].id) is None
    write_notes(notes(brain), folder)
    assert sorted(p.name for p in folder.glob("*.md")) == [f"Kitchen ({kitchen.id}).md", "mine.md"]


def test_an_edit_and_bad_text(world: tuple[Brain, AppConfig]) -> None:
    brain, _ = world
    note_id = write(brain, "Sam", "Likes\ntea\N{ZERO WIDTH SPACE}.")
    [line] = find(brain, "Sam").lines
    assert line.text == "Likes tea."
    with brain.run("note-line", dry_run=False) as run:
        assert edit(brain, run, line.id, "Likes coffee.") == note_id
        for bad in ("", " \n", "x" * 301):
            with pytest.raises(NotesError):
                edit(brain, run, line.id, bad)
        with pytest.raises(NotesError):
            edit(brain, run, 9999, "x")
    assert write(brain, "sam", "Plays chess.") == note_id  # the same note, in any letter case


def test_the_page_escapes_and_shows_each_source(world: tuple[Brain, AppConfig]) -> None:
    brain, config = world
    brain.conn.execute(
        "UPDATE messages SET sender_name = '<b>Riverside</b>', "
        "excerpt = 'We moved <script>x()</script> to Oslo in March.' WHERE uid = 101"
    )
    run_job(brain, config, [KEEP_1])
    write(brain, "Sam", "<img src=x>")
    ctx = Context(zone=ZONE, now=NOW, csrf="tok", allow_moves=False, model="m")
    page = notes_page(
        hub(brain, zone=ZONE, now=NOW), ctx, notes(brain), picked=None, mail=note_mail(brain)
    )
    assert "&lt;script&gt;x()" in page
    assert "<script>x()" not in page
    assert "<b>Riverside" not in page
    assert "<img" not in page
    assert "style=" not in page
    assert 'href="/email?m=' in page
    assert "Your words" in page
    assert page.count('value="keep"') == 7  # one email, six applications
