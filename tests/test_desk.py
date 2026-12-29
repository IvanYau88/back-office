"""Hugo's workplace: Hugo small and its state, "What needs you", and "What I did"
(`board/desk.py`, `board/worklog.py`, `board/hugo_mark.py`), on the made-up world."""

import re
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from hugo.board.desk import (
    desk_head,
    desk_state,
    did_list,
    did_section,
    last_done,
    needs,
    needs_list,
    needs_section,
    state_badge,
)
from hugo.board.hugo_mark import MOODS, hugo_mark
from hugo.board.page import Context
from hugo.board.views import Decision, Hub, Job, Jobs, Waiting, hub
from hugo.board.worklog import Done, work_log
from hugo.brain.store import Brain
from tests.board_world import seed, seed_hostile

NOW = datetime(2026, 6, 10, 16, 0, tzinfo=UTC)
ZONE = ZoneInfo("America/Chicago")
CTX = Context(zone=ZONE, now=NOW, csrf="x", allow_moves=False, model="fake-model")


def _hub(*, busy: tuple[str, ...] = (), decisions: int = 0, late: int = 0) -> Hub:
    cards = [
        Decision(key=f"a{n}", kind="move", at="2026-06-10T07:00:00Z", target="Hugo/Promo")
        for n in range(decisions)
    ]
    jobs = Jobs(
        open=[
            Job(
                n,
                "Initech",
                "Analyst",
                "applied",
                "2026-06-01",
                "2026-06-09T00:00:00Z",
                "2026-06-08",
                1,
                -2,
            )
            for n in range(late)
        ]
    )
    return Hub(
        run=None,
        decisions=cards,
        jobs=jobs,
        waiting=[],
        running=len(busy),
        worker_alive=True,
        next_triage=None,
        unseen=0,
        busy=busy,
    )


@pytest.fixture
def world(tmp_path: Path) -> Brain:
    brain = Brain.open(tmp_path / "state.db")
    seed(brain, now=NOW)
    seed_hostile(brain, now=NOW)
    return brain


# --- Hugo small -------------------------------------------------------------------------------


def test_hugo_small_is_the_lantern_with_two_eyes_in_each_mood() -> None:
    for mood in MOODS:
        mark = hugo_mark(mood)
        assert mark.startswith(f'<svg class="hm {mood}"')
        assert mark.count('class="hm-eye"') == 2
        assert mark.count('class="hm-light"') == 2
        assert 'class="hm-front"' in mark
        assert 'class="hm-back"' in mark
        assert " id=" not in mark  # a page holds many
        assert "style" not in mark
    with pytest.raises(ValueError, match="unknown mood"):
        hugo_mark("sleepy")


# --- Hugo's state at a desk comes from code ------------------------------------------------


def test_hugo_is_idle_with_nothing_running_and_nothing_waiting() -> None:
    assert desk_state(_hub(), "email") == desk_state(_hub(), "money")
    state = desk_state(_hub(), "email")
    assert (state.mood, state.label) == ("idle", "Idle")


def test_hugo_waits_on_you_with_amber_eyes_when_its_desk_needs_you() -> None:
    state = desk_state(_hub(decisions=3), "email")
    assert (state.mood, state.label) == ("waiting", "3 need you")
    assert desk_state(_hub(decisions=1), "email").label == "1 needs you"
    assert desk_state(_hub(decisions=3), "money").mood == "idle"  # another desk's decisions
    assert 'class="hm waiting"' in state_badge(state)


def test_working_wins_over_waiting_and_names_what_hugo_does() -> None:
    data = _hub(busy=("new_mail",), decisions=3)
    state = desk_state(data, "email")
    assert (state.mood, state.label) == ("working", "Sorting")
    assert desk_state(_hub(busy=("money_daily",)), "money").label == "Updating prices"
    assert desk_state(data, "jobs").mood == "idle"  # sorting mail is not work at Jobs
    assert desk_state(_hub(busy=("discord_reaction",)), "email").mood == "idle"


def test_a_desks_count_is_one_number_everywhere() -> None:
    data = _hub(decisions=4, late=2)
    assert needs(data, "email") == data.needs("email") == 4
    assert needs(data, "jobs") == 2
    assert needs(data, "decisions") == 4
    assert needs(data, "money") == 0


def test_a_desk_header_names_the_desk_and_shows_hugo() -> None:
    head = desk_head("Email", desk_state(_hub(decisions=2), "email"), heading_id="email-h")
    assert '<h1 id="email-h">Email</h1>' in head
    assert '<span class="dh-l">2 need you</span>' in head


# --- What I did: only real work, in code's words -----------------------------------------------


def test_what_i_did_is_hugos_own_work_from_records_that_exist(world: Brain) -> None:
    done = work_log(world.conn)
    texts = [entry.text for entry in done]
    assert "I sorted 8 emails, nothing moved (dry run)" in texts
    assert any(t.startswith("I linked ") for t in texts)
    assert all(t.startswith("I ") for t in texts)
    assert {entry.desk for entry in done} <= {"email", "jobs", "money"}
    # The owner's own work (setup, money records, corrections) is not Hugo's.
    assert not any("account" in t or "setup" in t or "correct" in t for t in texts)
    ats = [entry.at for entry in done]
    assert ats == sorted(ats, reverse=True)


def test_what_i_did_never_puts_sender_text_in_hugos_sentence(world: Brain) -> None:
    companies = [row[0] for row in world.conn.execute("SELECT company FROM applications")]
    assert "<b>Initech</b>" in companies
    [(initech,)] = world.conn.execute(
        "SELECT id FROM applications WHERE company = '<b>Initech</b>'"
    ).fetchall()
    with world.run("jobs", dry_run=False) as run:
        world.conn.execute(
            "INSERT INTO application_emails (application_id, message_id, sender, linked_by, "
            "run_id, linked_at) VALUES (?, '<later@example.invalid>', 'hr@initech.example', "
            "'sender', ?, '2026-06-10T15:00:00Z')",
            (initech, run.id),
        )
    done = work_log(world.conn)
    for entry in done:
        for company in companies:
            assert company not in entry.text
    linked = [e for e in done if e.about]
    assert linked  # a link to one application names it, apart from the sentence
    html = did_list(linked, CTX, limit=50)
    assert "<b>Initech</b>" not in html
    assert '<span class="about">&lt;b&gt;Initech&lt;/b&gt;</span>' in html
    assert [e.text for e in linked] == ["I linked 1 email to an application"]


def test_price_updates_are_money_work_and_a_failure_says_so_without_its_error(
    world: Brain,
) -> None:
    with world.run("money-daily", dry_run=False) as run:
        world.conn.execute(
            "INSERT INTO money_fetches (run_id, what, status, tickers, last_day, at) VALUES "
            "(?, 'prices', 'ok', 4, '2026-06-09', '2026-06-10T01:00:00Z'), "
            "(?, 'news', 'ok', 4, NULL, '2026-06-10T01:00:01Z'), "
            "(?, 'quotes', 'ok', 4, NULL, '2026-06-10T01:00:02Z'), "
            "(?, 'prices', 'failed', 4, NULL, '2026-06-10T02:00:00Z')",
            (run.id, run.id, run.id, run.id),
        )
        world.conn.execute(
            "UPDATE money_fetches SET error = 'host said <b>no</b>' WHERE status = 'failed'"
        )
    money = [entry.text for entry in work_log(world.conn) if entry.desk == "money"]
    assert money == [
        "I couldn't update prices: the fetch failed",
        "I looked for headlines on 4 holdings",
        "I updated prices at the Jun 9 close",
    ]


def test_a_triage_runs_words_follow_its_mode(world: Brain) -> None:
    world.conn.execute("UPDATE runs SET dry_run = 0 WHERE skill = 'yahoo-triage'")
    texts = [entry.text for entry in work_log(world.conn)]
    assert any(re.fullmatch(r"I sorted 8 emails and proposed \d+ moves?", t) for t in texts)
    world.conn.execute("UPDATE runs SET status = 'failed' WHERE skill = 'yahoo-triage'")
    texts = [entry.text for entry in work_log(world.conn)]
    assert "I sorted 8 emails before the run failed" in texts


def test_the_desk_parts_render_calm_when_empty_and_escape_what_is_stored(world: Brain) -> None:
    data = _hub()
    assert "Nothing needs you here." in needs_section(data, CTX, desk="email")
    assert "Nothing yet." in did_section(data, CTX, desk="jobs")
    assert last_done(data, "email", CTX) == ""
    data.done = [
        Done(
            "2026-06-10T07:34:00Z",
            "jobs",
            "I linked 1 email to an application",
            "/jobs",
            "<i>Acme</i>",
        )
    ]
    part = did_section(data, CTX, desk="jobs")
    assert '<span class="tm">02:34</span>' in part
    assert "&lt;i&gt;Acme&lt;/i&gt;" in part
    assert "<i>Acme" not in part


def test_what_needs_you_lists_a_desks_items_most_pressing_first(world: Brain) -> None:
    data = hub(world, zone=ZONE, now=NOW)
    email = needs_section(data, CTX, desk="email")
    assert 'id="email-needs-h">What needs you<span class="n">' in email
    assert email.index('class="chip warn">Rescue<') < email.index('class="chip key">Label<')
    assert "Contoso" not in email  # a job follow-up waits at Jobs
    jobs = needs_list(data, CTX, desk="jobs")
    assert "Contoso" in jobs
    assert "Rescue" not in jobs
    everything = needs_list(data, CTX, limit=100)
    assert everything.count('<li><a class="pv"') == len(data.waiting)


def test_desk_parts_never_carry_inline_style_or_script(world: Brain) -> None:
    data = hub(world, zone=ZONE, now=NOW)
    parts = "".join(
        [
            needs_section(data, CTX, desk="email"),
            did_section(data, CTX, desk="jobs"),
            last_done(data, "email", CTX),
            state_badge(desk_state(data, "email")),
        ]
    )
    assert not re.search(r"\sstyle\s*=", parts)
    assert "<script" not in parts
    assert not re.search(r"\son[a-z]+\s*=", parts)


def test_waiting_is_typed_as_the_views_build_it() -> None:
    item = Waiting(
        at="2026-06-10T07:00:00Z",
        area="jobs",
        title="t",
        detail="d",
        href="/jobs",
        kind="late",
        action="next step 2 days overdue",
        company="<b>X</b>",
    )
    data = _hub()
    data.waiting = [item]
    listed = needs_list(data, CTX, desk="jobs")
    assert 'class="chip bad">Overdue<' in listed
    assert "&lt;b&gt;X&lt;/b&gt;" in listed
