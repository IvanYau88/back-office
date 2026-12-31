"""Job tracking: code links, the three model decisions with a fake Ollama, the owner's edits,
follow-ups on the runtime, and what reaches the raw log."""

import io
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from hugo.brain.db import migrate
from hugo.brain.mailstate import MessageRecord, record_message
from hugo.brain.store import Actor, Brain, Run
from hugo.cli import main
from hugo.jobsearch import sources, store
from hugo.jobsearch.decide import JobMail, fallback_company, quote_found
from hugo.jobsearch.followup import FollowupJob, schedule_followups, timer_name
from hugo.jobsearch.tracker import JobSkills, load_job_skills, track
from hugo.mail.imap import MailClient
from hugo.model.backends import make_backend
from hugo.model.client import ModelClient
from hugo.model.trace import TraceWriter
from hugo.notify.dispatch import _counts, still_open
from hugo.notify.policy import NotifyPolicyError, check_message, message
from hugo.runtime.base import APPLICATION_QUIET
from hugo.runtime.scheduler import tick
from hugo.runtime.store import EventKind, Timer, add_outbox, events, outbox, timer
from hugo.runtime.worker import Worker
from hugo.skills.loader import load_skill
from tests.fakes import TEST_KEY, FakeOllama, make_config, model_config
from tests.mail_fakes import FakeImap, raw_email

REPO_SKILLS = Path(__file__).resolve().parents[1] / "skills"
SECRET_BODY = "SECRET-BODY-SENTENCE the offer is 123456 a year"
NOW = datetime(2026, 12, 15, 18, 0, tzinfo=UTC)


def mail(
    ref: str,
    *,
    sender: str = "talent@fabrikam.example",
    name: str = "Fabrikam Careers",
    subject: str = "Thank you for applying to Fabrikam",
    snippet: str = "We received your application for Junior Accountant.",
    sent_at: str = "2026-12-01T10:00:00Z",
    in_reply_to: str = "",
    references: tuple[str, ...] = (),
    owner_marked: bool = False,
) -> JobMail:
    return JobMail(
        ref=ref,
        message_id=f"<{ref}@mail.example>",
        in_reply_to=in_reply_to,
        references=references,
        sender_address=sender,
        sender_name=name,
        subject=subject,
        snippet=snippet,
        sent_at=sent_at,
        owner_marked=owner_marked,
    )


class World:
    def __init__(self, tmp_path: Path, answers: list[dict[str, Any] | str]) -> None:
        self.ollama = FakeOllama(
            answers=[a if isinstance(a, str) else json.dumps(a) for a in answers]
        )
        self.brain = Brain.open(tmp_path / "state.db")
        self.model = ModelClient(
            make_backend(model_config(self.ollama, name=self.ollama.name)),
            max_retries=2,
            boundary_key=TEST_KEY,
            brain=self.brain,
            traces=TraceWriter(tmp_path / "traces"),
        )
        self.skills: JobSkills = load_job_skills(lambda n: load_skill(REPO_SKILLS, n))

    def track(self, *mails: JobMail) -> Any:
        with self.brain.run("jobs", dry_run=True) as run:
            return track(self.brain, run, self.model, self.skills, list(mails))

    def owner_run(self) -> Any:
        return self.brain.run("jobs", dry_run=False)

    def log(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.brain.conn.execute("SELECT * FROM raw_log ORDER BY id")]


def schema_of(chat: dict[str, Any]) -> Any:
    return chat["format"]


# --- the decisions ---------------------------------------------------------------------------


def test_a_new_application_is_made_from_verified_quotes_and_dated_by_the_header(
    tmp_path: Path,
) -> None:
    world = World(
        tmp_path,
        [
            {"match": "new"},
            {"company_quote": "Fabrikam", "role_quote": "Junior Accountant"},
            {"stage": "no_change"},
        ],
    )
    report = world.track(mail("a1"))
    assert [e.outcome for e in report.emails] == ["new"]
    (app,) = store.applications(world.brain)
    assert (app.company, app.role, app.stage, app.source) == (
        "Fabrikam",
        "Junior Accountant",
        "applied",
        "mail",
    )
    assert app.first_seen == app.last_activity == "2026-12-01T10:00:00Z"
    (linked,) = store.emails_of(world.brain, app.id)
    assert (linked.linked_by, linked.message_id) == ("new", "<a1@mail.example>")
    # With no applications yet, the match enum is only new and not_job_related.
    match_schema = schema_of(world.ollama.chats[0])
    assert match_schema["properties"]["match"]["enum"] == ["new", "not_job_related"]


def test_the_match_enum_holds_exactly_the_candidate_ids(tmp_path: Path) -> None:
    world = World(tmp_path, [{"match": "app-2"}, {"stage": "interviewing"}])
    with world.owner_run() as run:
        for company in ("Contoso", "Northwind"):
            store.create(
                world.brain,
                run,
                company=company,
                role="Analyst",
                stage="applied",
                source="owner",
                first_seen="2026-11-01T00:00:00Z",
                actor=Actor.OWNER,
            )
    report = world.track(
        mail(
            "n1",
            sender="maya@northwind.example",
            name="Maya Lin",
            subject="Interview",
            snippet="We would like to invite you to interview.",
            sent_at="2099-01-01T00:00:00Z",  # after the owner added both
        )
    )
    enum = schema_of(world.ollama.chats[0])["properties"]["match"]["enum"]
    assert sorted(enum) == ["app-1", "app-2", "new", "not_job_related"]
    assert report.emails[0].application_id == 2
    assert store.application(world.brain, 2).stage == "interviewing"


def test_owner_marked_mail_cannot_be_called_not_job_related(tmp_path: Path) -> None:
    world = World(tmp_path, ['{"match": "not_job_related"}'] * 3)
    report = world.track(mail("m1", owner_marked=True))
    assert "not_job_related" not in schema_of(world.ollama.chats[0])["properties"]["match"]["enum"]
    assert report.emails[0].outcome == "needs_owner"
    assert store.mail_status(world.brain, "<m1@mail.example>") == "needs_owner"


def test_not_job_related_is_recorded_and_never_asked_again(tmp_path: Path) -> None:
    world = World(tmp_path, [{"match": "not_job_related"}])
    first = world.track(mail("x1"))
    again = world.track(mail("x1"))
    assert first.emails[0].outcome == "not_job_related"
    assert again.emails[0].outcome == "skipped"
    assert len(world.ollama.chats) == 1
    assert store.applications(world.brain) == []


def test_a_quote_not_in_the_email_is_retried_with_the_error(tmp_path: Path) -> None:
    world = World(
        tmp_path,
        [
            {"match": "new"},
            {"company_quote": "Fabrikam Inc.", "role_quote": "Junior Accountant"},
            {"company_quote": "Fabrikam", "role_quote": "Junior Accountant"},
            {"stage": "no_change"},
        ],
    )
    report = world.track(mail("q1"))
    assert report.emails[0].outcome == "new"
    assert (report.emails[0].quote_attempts, report.emails[0].quotes_failed) == (2, 1)
    retry = world.ollama.chats[2]["messages"][-1]["content"]
    assert "'Fabrikam Inc.' is not written exactly" in retry
    assert store.applications(world.brain)[0].company == "Fabrikam"


def test_quotes_that_never_verify_need_the_owner_and_change_nothing(tmp_path: Path) -> None:
    bad = {"company_quote": "Globex", "role_quote": "Chief Wizard"}
    world = World(tmp_path, [{"match": "new"}, bad, bad, bad])
    report = world.track(mail("q2"))
    assert report.emails[0].outcome == "needs_owner"
    assert store.applications(world.brain) == []
    assert store.mail_status(world.brain, "<q2@mail.example>") == "needs_owner"
    assert any(row["kind"] == "needs_owner" for row in world.log())


def test_an_empty_company_quote_falls_back_to_the_sender(tmp_path: Path) -> None:
    world = World(
        tmp_path,
        [{"match": "new"}, {"company_quote": "", "role_quote": ""}, {"stage": "screening"}],
    )
    report = world.track(
        mail("f1", sender="jo@litware.example", name="Jo Park", subject="Quick call?", snippet="")
    )
    app = store.applications(world.brain)[0]
    assert (app.company, app.role, app.stage) == ("Litware", "", "screening")
    assert report.emails[0].company_from == "sender"


def test_fallback_company_prefers_a_company_domain_then_the_display_name() -> None:
    assert fallback_company(mail("1", sender="a@careers.contoso.co.uk", name="X")) == "Contoso"
    assert fallback_company(mail("2", sender="no-reply@greenhouse.io", name="Acme Hiring")) == (
        "Acme Hiring"
    )
    assert fallback_company(mail("3", sender="pat@gmail.com", name="")) == "gmail.com"


def test_quotes_must_be_verbatim_but_ignore_spacing() -> None:
    email = mail("v", subject="Role:  Data   Analyst at Contoso", snippet="")
    assert quote_found("Data Analyst", email)
    assert not quote_found("data analyst", email)
    assert quote_found("Fabrikam Careers", email)  # the from line counts
    assert not quote_found("Litware", email)


def test_the_stage_already_set_is_no_change(tmp_path: Path) -> None:
    world = World(
        tmp_path,
        [
            {"match": "new"},
            {"company_quote": "Fabrikam", "role_quote": ""},
            {"stage": "applied"},
        ],
    )
    report = world.track(mail("s1"))
    assert report.emails[0].stage == "no_change"
    assert store.emails_of(world.brain, 1)[0].stage_after is None


# --- code links first --------------------------------------------------------------------------


def _seed(world: World) -> int:
    world.ollama.answers[:0] = [
        json.dumps({"match": "new"}),
        json.dumps({"company_quote": "Fabrikam", "role_quote": "Junior Accountant"}),
        json.dumps({"stage": "no_change"}),
    ]
    world.track(mail("seed"))
    return store.applications(world.brain)[0].id


def test_a_reply_in_the_thread_is_linked_by_code_without_a_match_call(tmp_path: Path) -> None:
    world = World(tmp_path, [])
    app_id = _seed(world)
    world.ollama.answers.append(json.dumps({"stage": "interviewing"}))
    report = world.track(
        mail(
            "r1",
            sender="hm@gmail.com",
            name="Hiring Manager",
            subject="Re: your application",
            snippet="Can you interview on Monday?",
            sent_at="2026-12-05T10:00:00Z",
            references=("<other@x.example>", "<seed@mail.example>"),
        )
    )
    assert (report.emails[0].linked_by, report.emails[0].application_id) == ("thread", app_id)
    assert [c["format"]["properties"].keys() for c in world.ollama.chats[3:]] == [
        {"stage": 0}.keys()
    ]
    app = store.application(world.brain, app_id)
    assert (app.stage, app.last_activity) == ("interviewing", "2026-12-05T10:00:00Z")


def test_sender_then_company_domain_link_but_a_hiring_platform_does_not(tmp_path: Path) -> None:
    world = World(tmp_path, [])
    _seed(world)
    world.ollama.answers += [json.dumps({"stage": "no_change"})] * 2
    report = world.track(
        mail(
            "d1",
            sender="talent@fabrikam.example",
            subject="Reminder",
            sent_at="2026-12-02T00:00:00Z",
        ),
        mail("d2", sender="ceo@fabrikam.example", subject="Hello", sent_at="2026-12-03T00:00:00Z"),
    )
    assert [e.linked_by for e in report.emails] == ["sender", "domain"]

    platform = World(tmp_path / "p", [])
    platform.ollama.answers[:0] = [
        json.dumps({"match": "new"}),
        json.dumps({"company_quote": "Acme", "role_quote": ""}),
        json.dumps({"stage": "no_change"}),
    ]
    platform.track(mail("g1", sender="no-reply@greenhouse.io", name="Acme", subject="Acme: thanks"))
    platform.ollama.answers.append(json.dumps({"match": "not_job_related"}))
    later = platform.track(mail("g2", sender="no-reply@greenhouse.io", name="Initech", subject="x"))
    assert later.emails[0].outcome == "not_job_related"  # asked the model, not linked by code


# --- the owner wins ------------------------------------------------------------------------------


def test_owner_stage_wins_over_an_older_email_but_not_a_newer_one(tmp_path: Path) -> None:
    world = World(tmp_path, [])
    app_id = _seed(world)
    with world.owner_run() as run:
        store.owner_edit(world.brain, run, app_id, stage="interviewing", company="Fabrikam Ltd")
    world.ollama.answers += [json.dumps({"stage": "rejected"})]
    world.track(mail("o1", subject="Older news", sent_at="2026-12-02T00:00:00Z"))
    app = store.application(world.brain, app_id)
    assert (app.stage, app.company) == ("interviewing", "Fabrikam Ltd")
    assert any(json.loads(r["data"]).get("change") == "stage_kept" for r in world.log())

    world.ollama.answers += [json.dumps({"stage": "offer"})]
    world.track(mail("o2", subject="Newer news", sent_at="2099-01-01T00:00:00Z"))
    app = store.application(world.brain, app_id)
    assert (app.stage, app.company) == ("offer", "Fabrikam Ltd")  # the company stays the owner's


def test_an_undone_stage_change_leaves_tracking_as_it_was(tmp_path: Path) -> None:
    world = World(tmp_path, [])
    app_id = _seed(world)
    before = store.application(world.brain, app_id)
    with world.owner_run() as run:
        store.owner_edit(world.brain, run, app_id, stage="offer")
        undone = store.undo_stage(world.brain, run, app_id)
        assert (undone.stage, undone.owner_set) == (before.stage, before.owner_set)
        with pytest.raises(store.JobsError, match="no stage change to undo"):
            store.undo_stage(world.brain, run, app_id)
    # An email from before the slip still moves it: undo left no word of the owner's behind.
    world.ollama.answers += [json.dumps({"stage": "interviewing"})]
    world.track(mail("u1", subject="Older news", sent_at="2026-12-02T00:00:00Z"))
    assert store.application(world.brain, app_id).stage == "interviewing"
    # And once an email has moved it on, there is nothing to undo.
    with world.owner_run() as run:
        store.owner_edit(world.brain, run, app_id, stage="offer")
    world.ollama.answers += [json.dumps({"stage": "rejected"})]
    world.track(mail("u2", subject="Newer news", sent_at="2099-01-01T00:00:00Z"))
    with world.owner_run() as run, pytest.raises(store.JobsError, match="no stage change"):
        store.undo_stage(world.brain, run, app_id)


def test_owner_edits_are_logged_as_corrections(tmp_path: Path) -> None:
    world = World(tmp_path, [])
    app_id = _seed(world)
    with world.owner_run() as run:
        store.owner_edit(world.brain, run, app_id, next_step_due="2026-12-20", role="Accountant")
    rows = [r for r in world.log() if r["kind"] == "correction"]
    assert rows
    assert rows[-1]["actor"] == "owner"
    data = json.loads(rows[-1]["data"])
    assert data["fields"] == ["next_step_due", "role"]
    with world.owner_run() as run, pytest.raises(store.JobsError, match="not a date"):
        store.owner_edit(world.brain, run, app_id, next_step_due="next week")


def test_unlink_sticks_and_merge_moves_emails(tmp_path: Path) -> None:
    world = World(tmp_path, [])
    app_id = _seed(world)
    with world.owner_run() as run:
        other = store.create(
            world.brain,
            run,
            company="Fabrikam",
            role="Accountant",
            stage="screening",
            source="owner",
            first_seen="2026-11-20T00:00:00Z",
            actor=Actor.OWNER,
        )
        store.owner_merge(world.brain, run, other, app_id)
    assert [e.message_id for e in store.emails_of(world.brain, other)] == ["<seed@mail.example>"]
    assert store.application(world.brain, app_id).merged_into == other
    assert [a.id for a in store.applications(world.brain)] == [other]

    with world.owner_run() as run:
        store.owner_unlink(world.brain, run, message_id="<seed@mail.example>")
    again = world.track(mail("seed"))
    assert again.emails[0].outcome == "skipped"
    assert store.emails_of(world.brain, other) == []


def test_owner_link_moves_an_email_between_applications(tmp_path: Path) -> None:
    world = World(tmp_path, [])
    app_id = _seed(world)
    with world.owner_run() as run:
        other = store.create(
            world.brain,
            run,
            company="Contoso",
            role="",
            stage="applied",
            source="owner",
            first_seen="2026-11-20T00:00:00Z",
            actor=Actor.OWNER,
        )
        store.owner_link(world.brain, run, other, message_id="<seed@mail.example>")
    assert store.emails_of(world.brain, app_id) == []
    (moved,) = store.emails_of(world.brain, other)
    assert moved.linked_by == "owner"


def test_the_cli_edits_as_the_owner(tmp_path: Path) -> None:
    config_path = _config_file(tmp_path)
    out = io.StringIO()
    assert (
        main(
            [
                "--config",
                str(config_path),
                "jobs",
                "add",
                "--company",
                "Contoso",
                "--role",
                "Analyst",
                "--next-step",
                "2026-12-20",
            ],
            out,
        )
        == 0
    )
    assert (
        main(["--config", str(config_path), "jobs", "set", "1", "--stage", "screening"], out) == 0
    )
    assert main(["--config", str(config_path), "jobs", "list"], out) == 0
    assert main(["--config", str(config_path), "jobs", "show", "1"], out) == 0
    text = out.getvalue()
    assert "Contoso / Analyst" in text
    assert "screening" in text
    assert "2026-12-20" in text
    assert main(["--config", str(config_path), "jobs", "set", "1", "--next-step", "soon"], out) == 1


def _config_file(tmp_path: Path) -> Path:
    path = tmp_path / "hugo.toml"
    path.write_text(
        f"""
[model]
backend = "ollama"
name = "m"
base_url = "http://127.0.0.1:11434"
num_ctx = 4096
temperature = 0.0
connect_timeout_s = 1.0
request_timeout_s = 1.0
[limits]
max_retries = 2
[paths]
data_dir = "{tmp_path / "data"}"
skills_dir = "{REPO_SKILLS}"
env_file = "{tmp_path / ".env"}"
[mail]
host = "imap.mail.yahoo.com"
timeout_s = 1.0
[triage]
inbox_limit = 5
spam_limit = 0
history_days = 7
allow_moves = false
""",
        encoding="utf-8",
    )
    return path


# --- no bodies ------------------------------------------------------------------------------------


def test_no_body_text_reaches_the_raw_log_or_the_tables(tmp_path: Path) -> None:
    world = World(
        tmp_path,
        [
            {"match": "new"},
            {"company_quote": "Fabrikam", "role_quote": "Junior Accountant"},
            {"stage": "offer"},
        ],
    )
    world.track(mail("b1", snippet=f"Junior Accountant. {SECRET_BODY}"))
    dump = "\n".join(world.brain.conn.iterdump())
    assert "SECRET-BODY-SENTENCE" not in dump
    assert "123456" not in dump


# --- reading the ledger ---------------------------------------------------------------------------


def test_sources_read_important_ledger_mail_read_only(tmp_path: Path) -> None:
    imap = FakeImap()
    uid = imap.add(
        "INBOX",
        raw_email(
            sender="Fabrikam Careers <talent@fabrikam.example>",
            subject="Thank you for applying",
            body="We received your application.",
            message_id="<led1@fabrikam.example>",
            headers={"References": "<a@x.example> <b@x.example>"},
        ),
        sender="talent@fabrikam.example",
    )
    imap.add("INBOX", raw_email(message_id="<bill@power.example>"))
    brain = Brain.open(tmp_path / "state.db")
    with brain.run("yahoo-triage", dry_run=True) as run:
        for n, (mid, label) in enumerate(
            [("<led1@fabrikam.example>", "important"), ("<bill@power.example>", "promo")]
        ):
            record_message(brain, run, _record(uid + n, mid, label, run))
    pointers = sources.to_track(brain)
    assert [p.message_id for p in pointers] == ["<led1@fabrikam.example>"]
    client = MailClient(imap, live=False)
    (read,) = sources.read(client, pointers)
    assert read.references == ("<a@x.example>", "<b@x.example>")
    assert read.sent_at == "2026-12-11T09:30:00Z"
    assert read.ref == f"yahoo:INBOX:{imap.uidvalidity}:{uid}"


def _record(uid: int, message_id: str, label: str, run: Run) -> MessageRecord:
    return MessageRecord(
        folder="INBOX",
        uidvalidity=FakeImap().uidvalidity,
        uid=uid,
        message_id=message_id,
        in_reply_to="",
        sender="talent@fabrikam.example",
        sent_at="2026-12-11T09:30:00+00:00",
        label=label,
        status="labelled",
        decided_by="model",
        planned_folder=None,
        moved_to=None,
    )


# --- follow-ups on the runtime ---------------------------------------------------------


def test_a_quiet_application_gets_one_followup_in_the_outbox(tmp_path: Path) -> None:
    world = World(tmp_path, [])
    app_id = _seed(world)  # last news 2026-12-01
    brain = world.brain
    with brain.run("jobs", dry_run=True) as run:
        assert schedule_followups(brain, run, quiet_days=14, now=NOW) == 1
        assert schedule_followups(brain, run, quiet_days=14, now=NOW) == 0  # unchanged
    assert _timer(brain, app_id).next_due == "2026-12-15T10:00:00Z"

    fired = tick(brain, now=NOW, poll=None)
    assert fired.fired == [timer_name(app_id)]
    (event,) = events(brain)
    assert event.kind is EventKind.APPLICATION_FOLLOWUP

    config = make_config(tmp_path)
    worker = Worker(
        brain, config, {EventKind.APPLICATION_FOLLOWUP: FollowupJob(config)}, clock=lambda: NOW
    )
    worker.start()
    try:
        report = worker.run_once()
    finally:
        worker.stop()
    assert report is not None
    assert report.status == "done"
    (entry,) = outbox(brain, pending_only=True)
    assert entry.text == "1 application needs a follow-up, check Hugo"
    reported = brain.conn.execute("SELECT what, pointer FROM reported").fetchall()
    assert [tuple(r) for r in reported] == [
        (APPLICATION_QUIET, f"application:{app_id}:2026-12-01T10:00:00Z")
    ]


def test_news_moves_the_followup_and_a_stale_event_reports_nothing(tmp_path: Path) -> None:
    world = World(tmp_path, [])
    app_id = _seed(world)
    brain = world.brain
    with brain.run("jobs", dry_run=True) as run:
        schedule_followups(brain, run, quiet_days=14, now=NOW)
    tick(brain, now=NOW, poll=None)  # the event is pending
    world.ollama.answers.append(json.dumps({"stage": "no_change"}))
    world.track(mail("late", subject="Update", sent_at="2026-12-14T00:00:00Z"))
    with brain.run("jobs", dry_run=True) as run:
        assert schedule_followups(brain, run, quiet_days=14, now=NOW) == 1
    assert _timer(brain, app_id).next_due == "2026-12-28T00:00:00Z"
    config = make_config(tmp_path)
    with brain.run("jobs-followup", dry_run=True) as run:
        result = FollowupJob(config)(brain, run, events(brain), earlier=[])
    assert result.quiet_applications == []

    with world.owner_run() as run:
        store.owner_edit(brain, run, app_id, stage="rejected")
    with brain.run("jobs", dry_run=True) as run:
        schedule_followups(brain, run, quiet_days=14, now=NOW)
    assert _timer(brain, app_id).status == "done"


def test_the_followup_nudge_is_a_fixed_count_sentence() -> None:
    assert message(emails=0, jobs=0, followups=2) == "2 applications need a follow-up, check Hugo."
    assert message(emails=1, jobs=0, actions=1, followups=1) == (
        "1 email needs you, 1 action waits for you and 1 application needs a follow-up, check Hugo."
    )
    with pytest.raises(NotifyPolicyError):
        check_message("1 application needs a follow-up at Contoso, check Hugo.")


def test_a_followup_outbox_entry_counts_until_the_application_has_news(tmp_path: Path) -> None:
    world = World(tmp_path, [])
    app_id = _seed(world)
    brain = world.brain
    with brain.run("jobs-followup", dry_run=True) as run:
        entry = add_outbox(
            brain,
            run,
            "1 application needs a follow-up, check Hugo",
            reported=[(APPLICATION_QUIET, f"application:{app_id}:2026-12-01T10:00:00Z", "")],
            now=NOW,
        )
    assert _counts(brain, [entry]) == (0, 0, 0, 1, 0)
    assert still_open(brain, [entry]) == (0, 0, 0, 1, 0)
    world.ollama.answers.append(json.dumps({"stage": "no_change"}))
    world.track(mail("news", subject="Update", sent_at="2026-12-10T00:00:00Z"))
    assert still_open(brain, [entry]) == (0, 0, 0, 0, 0)  # a reminder would be dropped


def test_migrations_11_and_12_keep_runtime_rows(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "s.db", isolation_level=None)
    migrate(conn, target=10)
    conn.executescript(
        """
        INSERT INTO runs VALUES ('r1', 'runtime', 1, 'a', 'b', 'done');
        INSERT INTO events (id, source, source_id, kind, payload, status, created_at,
            not_before, updated_at) VALUES (7, 'timer', 't@1', 'triage_nightly', '{}',
            'pending', 'a', 'a', 'a');
        INSERT INTO timers (id, name, kind, action, recurrence, next_due, status, created_at,
            updated_at) VALUES (3, 'nightly-triage', 'schedule', 'triage_nightly', '{}', 'x',
            'active', 'a', 'a');
        INSERT INTO outbox VALUES (2, 'r1', '1 email needs you, check Hugo', 'pending', 'a',
            NULL, NULL, NULL);
        INSERT INTO reported VALUES (5, 'email_needs_owner', 'p', '', 2, 'a');
        INSERT INTO notify_sends (id, channel, status, emails, jobs, not_before, created_at,
            updated_at, sent_at, discord_message) VALUES (4, 'discord', 'sent', 1, 0, 'a', 'a',
            'a', 'a', '12345678901234567');
        INSERT INTO notify_items VALUES (2, 4);
        """
    )
    assert migrate(conn, target=12) == 12
    assert conn.execute("SELECT id, kind FROM events").fetchone() == (7, "triage_nightly")
    assert conn.execute("SELECT id, name FROM timers").fetchone() == (3, "nightly-triage")
    assert conn.execute("SELECT followups, discord_message FROM notify_sends").fetchone() == (
        0,
        "12345678901234567",
    )
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    seq = dict(conn.execute("SELECT name, seq FROM sqlite_sequence").fetchall())
    assert (seq["events"], seq["timers"], seq["reported"], seq["notify_sends"]) == (7, 3, 5, 4)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO application_emails (application_id, message_id, linked_by, run_id, "
            "linked_at, stage_after) VALUES (1, '<m@x>', 'model', 'r1', 'a', 'offer')"
        )


def _timer(brain: Brain, app_id: int) -> Timer:
    found = timer(brain, timer_name(app_id))
    assert found is not None
    return found


def test_a_model_match_never_becomes_a_sender_link_for_later_mail(tmp_path: Path) -> None:
    world = World(tmp_path, [])
    app_id = _seed(world)
    world.ollama.answers += [
        json.dumps({"match": f"app-{app_id}"}),  # a wrong match by the model
        json.dumps({"stage": "no_change"}),
        json.dumps({"match": "not_job_related"}),  # the next one is asked, not linked by code
    ]
    report = world.track(
        mail(
            "v1",
            sender="alerts@vpn.example",
            name="VPN",
            subject="Login",
            sent_at="2026-12-02T00:00:00Z",
        ),
        mail(
            "v2",
            sender="alerts@vpn.example",
            name="VPN",
            subject="Login",
            sent_at="2026-12-03T00:00:00Z",
        ),
    )
    assert [e.outcome for e in report.emails] == ["linked", "not_job_related"]
    assert world.ollama.answers == []
