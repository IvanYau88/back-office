"""The morning brief: what it gathers, how its opening is checked, and that it is on Home after
the scheduler fires its timer. Offline, on the made-up world."""

import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from hugo.board.home import home_page
from hugo.board.page import Context
from hugo.board.views import hub
from hugo.brain.store import Brain
from hugo.brief.store import MorningBrief, figures, gather, load
from hugo.brief.write import opening_problems, plain_opening, write_brief
from hugo.config import AppConfig, MoneyConfig, RuntimeConfig
from hugo.model.backends import make_backend
from hugo.model.client import ModelClient
from hugo.model.trace import TraceWriter
from hugo.money.daily import MoneyBriefJob
from hugo.runtime.clock import iso
from hugo.runtime.scheduler import ensure_timers, tick
from hugo.runtime.store import EventKind
from hugo.runtime.worker import Worker
from tests.board_world import UIDVALIDITY, seed, seed_hostile
from tests.fakes import TEST_KEY, FakeOllama, model_config
from tests.money_world import made_up_market, seed_money

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def now(monkeypatch: pytest.MonkeyPatch) -> datetime:
    """23:00 local, also for raw_log, since "overnight" is read from its times."""
    at = datetime(2026, 12, 16, 5, 0, tzinfo=UTC)
    monkeypatch.setattr("hugo.brain.store.now_iso", lambda: iso(at))
    return at


@pytest.fixture
def world(config: AppConfig, now: datetime) -> Iterator[tuple[Brain, AppConfig]]:
    config = replace(
        config,
        paths=replace(config.paths, skills_dir=REPO / "skills"),
        money=MoneyConfig(dir=REPO / "money"),
        runtime=RuntimeConfig(time_zone="America/Chicago"),
    )
    brain = Brain.open(config.paths.state_db)
    seed(brain, now=now)
    seed_money(brain, config, now=now)
    yield brain, config
    brain.close()


def a_model(brain: Brain, tmp_path: Path, answers: list[str]) -> tuple[ModelClient, FakeOllama]:
    ollama = FakeOllama(answers=list[str | dict[str, Any]](answers))
    client = ModelClient(
        make_backend(model_config(ollama, name=ollama.name)),
        max_retries=2,
        boundary_key=TEST_KEY,
        brain=brain,
        traces=TraceWriter(tmp_path / "traces"),
    )
    return client, ollama


def said(text: str) -> str:
    return json.dumps({"opening": text})


def home(brain: Brain, config: AppConfig, now: datetime) -> str:
    zone = config.runtime.zone
    ctx = Context(zone=zone, now=now, csrf="x", allow_moves=False, model="m")
    return home_page(hub(brain, zone=zone, now=now), ctx, load(brain, now.astimezone(zone).date()))


def test_the_timer_puts_the_brief_on_home(
    world: tuple[Brain, AppConfig], tmp_path: Path, now: datetime
) -> None:
    """The scheduled path: the timer fires at brief_at, the worker writes, Home shows it."""
    brain, config = world
    ensure_timers(brain, config, now=now)
    row = brain.conn.execute("SELECT next_due FROM timers WHERE name = 'money-brief'").fetchone()
    due = datetime.fromisoformat(row[0].replace("Z", "+00:00"))
    assert due.astimezone(config.runtime.zone).strftime("%H:%M") == "06:30"
    assert due - now == timedelta(hours=7, minutes=30)
    model, ollama = a_model(
        brain, tmp_path, [said("1 important email came in overnight, and I was unsure about 1.")]
    )
    fake = made_up_market(now.date())
    fake.feeds = {}  # no headline to sort, so one model call
    job = MoneyBriefJob(
        config, open_market=lambda: fake, open_model=lambda _: model, clock=lambda: due
    )
    tick(brain, now=due, poll=None)
    worker = Worker(
        brain, config, {EventKind.MONEY_BRIEF: job}, clock=lambda: due, holder="t", pid=1
    )
    worker.start()
    brain.conn.execute(
        "UPDATE events SET status = 'done', done_at = ? WHERE kind != 'money_brief' "
        "AND status = 'pending'",
        (row[0],),
    )
    report = worker.run_once()
    assert report is not None
    assert report.status == "done", report.error
    page = home(brain, config, due)
    assert "Morning brief" in page
    assert "Riverside Dental" in page
    assert "Alex Moreno" in page
    assert "$" in page
    assert ollama.chats


def test_the_model_sees_counts_only(
    world: tuple[Brain, AppConfig], tmp_path: Path, now: datetime
) -> None:
    brain, config = world
    seed_hostile(brain, now=now)
    good = "1 important email came in overnight, and I was unsure about 1 more."
    model, ollama = a_model(brain, tmp_path, [said(good)])
    with brain.run("money-brief", dry_run=False) as run:
        brief = write_brief(brain, run, config, model, now=now)
    assert (brief.opening, brief.written_by) == (good, "model")
    sent = json.dumps(ollama.chats[0])
    for secret in ("riverside", "dental", "lease", "Alex", "northwind"):
        assert secret.casefold() not in sent.casefold()
    log = " ".join(r[0] for r in brain.conn.execute("SELECT data FROM raw_log"))
    assert "Riverside" not in log


def test_a_bad_opening_or_no_model_falls_back_to_code(
    world: tuple[Brain, AppConfig], tmp_path: Path, now: datetime
) -> None:
    brain, config = world
    model, _ = a_model(brain, tmp_path, [said("7 important emails came in overnight.")] * 3)
    for client in (model, None):
        with brain.run("money-brief", dry_run=False) as run:
            brief = write_brief(brain, run, config, client, now=now)
        assert brief.written_by == "code"
        assert brief.opening == plain_opening(brief)
        assert brief.opening.startswith("1 important email came in overnight.")
    assert brain.conn.execute("SELECT count(*) FROM morning_briefs").fetchone()[0] == 1


def test_overnight_is_when_hugo_first_saw_it(world: tuple[Brain, AppConfig], now: datetime) -> None:
    """The nightly sort decides yesterday's mail again and rewrites `updated_at`; that must not
    make it new. raw_log is append-only, so the old email is one seen days later than now."""
    brain, config = world
    assert [m.sender_name for m in gather(brain, config, now=now).mail] == [
        "Riverside Dental",
        "Alex Moreno",
    ]
    later = now + timedelta(days=3)
    brain.conn.execute("UPDATE messages SET updated_at = ?", (later.isoformat(),))
    old = gather(brain, config, now=later)
    assert (old.mail, old.other_mail) == ([], 0)


def test_the_owners_label_wins(world: tuple[Brain, AppConfig], now: datetime) -> None:
    brain, config = world
    run, log = brain.conn.execute("SELECT run_id, id FROM raw_log LIMIT 1").fetchone()
    for uid, hugo, label in ((101, "important", "promo"), (106, "receipts_bills", "important")):
        brain.conn.execute(
            "INSERT INTO corrections (at, run_id, triage_run_id, log_id, source, sender, folder, "
            "uidvalidity, uid, hugo_label, label) VALUES ('2026-01-01T00:00:00Z', ?, ?, ?, "
            "'owner', 'x@x.example', 'Inbox', ?, ?, ?, ?)",
            (run, run, log, UIDVALIDITY, uid, hugo, label),
        )
    subjects = [m.subject for m in gather(brain, config, now=now).mail]
    assert "Your December statement is ready" in subjects
    assert not any("cleaning" in s for s in subjects)


GIVEN = {
    "Important emails overnight": "3",
    "Emails I was unsure about": "1",
    "Job steps overdue": "0",
    "Portfolio at the last close": "down 1.07%",
}


@pytest.mark.parametrize(
    "text",
    [
        "1 important email came in overnight.",  # a real figure beside the wrong thing
        "Two important emails came in overnight.",
        "No important emails came in overnight.",
        "3 important emails came in, and your portfolio rose 1.07%.",
        "Your portfolio was down 1.07%.",  # says nothing about mail
        "3 important emails came in, and 1 job step is overdue.",
        "3 important emails came in. I have processed these figures for you.",
        "3 important emails came in, one of them from Acme.",
    ],
)
def test_an_opening_with_a_wrong_fact_is_refused(text: str) -> None:
    assert opening_problems(text, GIVEN)


def test_a_right_opening_passes() -> None:
    text = "3 important emails came in overnight. Your portfolio was down 1.07% at the last close."
    assert opening_problems(text, GIVEN) == []


def test_home_escapes_and_says_when_the_sort_is_missing(
    world: tuple[Brain, AppConfig], now: datetime
) -> None:
    brain, config = world
    brain.conn.execute(
        "UPDATE messages SET subject = '<script>x()</script>', excerpt = '<img src=x>'"
    )
    with brain.run("money-brief", dry_run=False) as run:
        brief = write_brief(brain, run, config, None, now=now)
    page = home(brain, config, now)
    assert "&lt;script&gt;x()" in page
    assert "<script>x()" not in page
    assert "<img src=x>" not in page
    assert "style=" not in page
    assert not brief.sorted_ok
    assert "sort had not finished" in page
    assert "Morning brief" not in home(brain, config, now + timedelta(days=1))  # today's only


def test_figures_never_hold_a_dollar_amount() -> None:
    brief = MorningBrief(
        day="2026-12-16",
        since="",
        sorted_ok=True,
        value=54_900.0,
        day_change=-88.0,
        day_return=-0.0016,
    )
    assert "$" not in json.dumps(figures(brief))
    assert figures(brief)["Portfolio at the last close"] == "down 0.16%"
