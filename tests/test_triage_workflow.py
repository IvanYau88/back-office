"""The triage state machine with a fake Gmail and fake backends. No real mail, no real model."""

import ast
import inspect
import json
import re
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

import back_office.triage as triage_package
from back_office.admin.decisions import Choice
from back_office.decide.backends import BackendError
from back_office.decide.switch import SendReason
from back_office.evals.cases import EmailCase, Suite, load_suite
from back_office.gmail.client import MAX_UNREAD, connect
from back_office.gmail.errors import GoogleApiError
from back_office.gmail.http import GoogleHttp
from back_office.gmail.secret import Secret
from back_office.gmail.storage import ClientInfo, SecretsStore, StoredToken
from back_office.logs import LogRecord, StepStatus, StepType
from back_office.tasks import TaskStatus, parse_result
from back_office.triage.proposal import NOTHING_DONE, ProposedAction
from back_office.triage.workflow import CATEGORIES, OTHER, QUESTION, State, run_triage
from tests.decide_fakes import World as DecideWorld
from tests.decide_fakes import answer, entry, mail_source
from tests.fakes import make_gmail_config
from tests.gmail_fakes import (
    CLIENT_ID,
    CLIENT_SECRET,
    WORK_EMAIL,
    WORK_REFRESH_TOKEN,
    FakeGoogle,
    address_of,
    message_resource,
    open_mailbox,
    two_accounts,
    unread_ok,
    write_token,
)
from tests.triage_fakes import LANDLORD_BODY, FakeSummarizer, TriageWorld, summary

ROOT = Path(__file__).resolve().parents[1]
ACCOUNT = "personal"
NEEDS, NEWS, SUSPECT = "needs-action", "newsletter-or-promo", "suspicious"
LANDLORD_QUOTE = "Please reply by Thursday 12 March to tell us which slot works."


def decide_world(*options: str) -> DecideWorld:
    return DecideWorld(local=[answer(option, 0.9) for option in options])


def cards(world: TriageWorld) -> list[dict[str, object]]:
    overview = world.admin.service.overview()
    column = next(c for c in overview["columns"] if c["key"] == "needs_you")
    return list(column["cards"])


def test_the_categories_are_the_eval_labels_plus_other() -> None:
    suite = load_suite(ROOT / "evals/cases/email_classification.toml", Suite.EMAIL_CLASSIFICATION)
    used = {case.label for case in suite.cases if isinstance(case, EmailCase)}
    assert used
    assert used <= set(CATEGORIES)
    assert CATEGORIES[-1] == OTHER
    assert OTHER not in CATEGORIES[:-1]
    assert len(set(CATEGORIES)) == len(CATEGORIES) == 6
    assert all(f"- {name}:" in QUESTION for name in CATEGORIES)


def test_unread_mail_is_classified_and_the_ones_that_need_you_land_in_needs_you(
    tmp_path: Path,
) -> None:
    summarizer = FakeSummarizer(
        [
            summary("The landlord needs a boiler slot by Thursday.", LANDLORD_QUOTE),
            summary("Someone wants the code you were texted.", "Send the code we texted you"),
            summary("Something odd.", "A message nothing in the list describes."),
        ]
    )
    world = TriageWorld(
        tmp_path, decide=decide_world(NEEDS, NEWS, SUSPECT, OTHER), summarizer=summarizer
    )

    report = run_triage(world.gmail, world.setup)

    assert report.state is State.DONE
    assert report.error is None
    assert [o.category for o in report.outcomes] == [NEEDS, NEWS, SUSPECT, OTHER]
    assert [o.action for o in report.outcomes] == [
        ProposedAction.REPLY,
        None,
        ProposedAction.REPORT_SUSPICIOUS,
        ProposedAction.REVIEW,
    ]
    assert len(report.proposals) == 3
    assert len(summarizer.texts) == 3  # the newsletter was never summarized
    waiting = cards(world)
    assert len(waiting) == 3
    assert world.admin.service.overview()["needs_you_count"] == 3
    assert {c["status"] for c in waiting} == {"needs_you"}


def test_a_proposal_record_has_a_capped_summary_verified_quotes_and_the_action_in_words(
    tmp_path: Path,
) -> None:
    long = " ".join(["word"] * 300)
    summarizer = FakeSummarizer([summary(long, LANDLORD_QUOTE, "A QUOTE THE MAIL NEVER HAD")])
    world = TriageWorld(
        tmp_path,
        google=FakeGoogle().add_messages(
            message_resource("m1", subject="Boiler service", body=LANDLORD_BODY)
        ),
        decide=decide_world(NEEDS),
        summarizer=summarizer,
    )
    report = run_triage(world.gmail, world.setup)

    (outcome,) = report.proposals
    directory = world.admin.state_dir / str(outcome.task_id)
    meta = json.loads((directory / "meta.json").read_text())
    assert meta["status"] == TaskStatus.NEEDS_YOU.value
    assert meta["agent"] == "triage"
    assert meta["request_id"] == report.request_id
    assert meta["terminal_state"] == "proposed"
    parsed = parse_result((directory / "result.md").read_text())
    assert len(parsed.summary.split()) <= 100
    assert parsed.evidence == (("gmail:personal:m1", LANDLORD_QUOTE),)  # the invented one is gone
    assert "Proposed action: Reply to this message" in parsed.details
    assert "Category: needs-action (confidence 0.90, decided by local)." in parsed.details
    assert NOTHING_DONE in parsed.details
    assert outcome.summary_from_model
    assert outcome.problem is None


def test_every_proposal_of_a_run_shares_one_request_id(tmp_path: Path) -> None:
    world = TriageWorld(tmp_path, decide=decide_world(NEEDS, NEWS, SUSPECT, OTHER))
    world.summarizer.script(*[summary("x", "y")] * 3)  # unverifiable: fallback summaries
    report = run_triage(world.gmail, world.setup)
    requests = {
        json.loads((world.admin.state_dir / str(o.task_id) / "meta.json").read_text())["request_id"]
        for o in report.proposals
    }
    assert requests == {report.request_id}


def test_a_message_decide_cannot_sort_goes_to_the_captain_with_no_category(
    tmp_path: Path,
) -> None:
    # Local and subagent both answer below the threshold: NeedsCaptain.
    unsure = DecideWorld(local=[answer(NEWS, 0.2)], subagent=[answer(NEWS, 0.3)])
    world = TriageWorld(
        tmp_path,
        google=FakeGoogle().add_messages(message_resource("m1", subject="Odd", body="Hmm.")),
        decide=unsure,
        summarizer=FakeSummarizer([summary("Unclear.", "Hmm.")]),
    )
    report = run_triage(world.gmail, world.setup)
    (outcome,) = report.outcomes
    assert outcome.category is None
    assert outcome.action is ProposedAction.REVIEW
    assert outcome.task_id is not None
    detail = world.admin.service.task_detail(outcome.task_id)
    assert "No backend gave a confident answer" in json.dumps(detail)


def test_a_summary_with_no_verifiable_quote_is_replaced_by_one_written_by_code(
    tmp_path: Path,
) -> None:
    world = TriageWorld(
        tmp_path,
        google=FakeGoogle().add_messages(
            message_resource("m1", subject="Boiler service", sender="Okoye <l@o.example>")
        ),
        decide=decide_world(NEEDS),
        summarizer=FakeSummarizer([summary("They want money.", "pay 5000 now")]),
    )
    report = run_triage(world.gmail, world.setup)
    (outcome,) = report.proposals
    assert not outcome.summary_from_model
    assert outcome.problem == "unverified_summary"
    parsed = parse_result((world.admin.state_dir / str(outcome.task_id) / "result.md").read_text())
    assert parsed.summary == "From Okoye <l@o.example>: Boiler service"
    assert parsed.evidence == (("gmail:personal:m1", "Subject: Boiler service"),)


@pytest.mark.parametrize("bad", [RuntimeError("boom"), BackendError("quotes the mail")])
def test_a_summarizer_that_fails_never_hides_the_message(tmp_path: Path, bad: Exception) -> None:
    world = TriageWorld(
        tmp_path,
        google=FakeGoogle().add_messages(message_resource("m1", subject="S", body="B")),
        decide=decide_world(SUSPECT),
        summarizer=FakeSummarizer([bad]),
    )
    report = run_triage(world.gmail, world.setup)
    (outcome,) = report.proposals
    assert report.state is State.DONE
    assert outcome.problem == type(bad).__name__  # the class name, never the message
    assert "quotes the mail" not in repr(report)


def test_an_empty_inbox_is_done_and_writes_nothing(tmp_path: Path) -> None:
    world = TriageWorld(tmp_path, google=FakeGoogle(unread_reply=unread_ok()))
    report = run_triage(world.gmail, world.setup)
    assert report.state is State.DONE
    assert report.outcomes == ()
    assert list(world.admin.state_dir.iterdir()) == []
    assert world.decide.logger.records == []


def test_a_message_that_cannot_be_read_is_reported_and_the_rest_go_on(tmp_path: Path) -> None:
    google = FakeGoogle().add_messages(*[message_resource(f"m{i}", body="B") for i in (1, 2, 3)])
    google.messages["m2"] = (500, {"error": {"status": "INTERNAL"}})
    world = TriageWorld(tmp_path, google=google, decide=decide_world(NEWS, NEWS))
    report = run_triage(world.gmail, world.setup)
    assert report.state is State.DONE
    skipped = [o for o in report.outcomes if o.problem]
    assert [(o.message_id, o.problem) for o in skipped] == [("m2", GoogleApiError.__name__)]
    assert sorted(o.message_id for o in report.outcomes) == ["m1", "m2", "m3"]


class FailingDecisionLogger:
    """Fails every DECISION write, as a full disk would."""

    def write(self, record: LogRecord) -> None:
        if record.step_type is StepType.DECISION:
            raise OSError("disk full")


def test_a_failed_decision_log_write_fails_the_run_instead_of_raising(tmp_path: Path) -> None:
    world = TriageWorld(tmp_path, decide=decide_world(NEEDS, NEWS, SUSPECT, OTHER))
    world.setup = replace(
        world.setup, decisions=replace(world.setup.decisions, logger=FailingDecisionLogger())
    )
    report = run_triage(world.gmail, world.setup)
    assert report.state is State.FAILED
    assert report.error == "OSError"
    assert report.outcomes[0].problem == "OSError"
    assert report.proposals == ()
    assert len(world.decide.local.requests) == 1  # it stopped at the first message
    assert "disk full" not in repr(report)


def test_a_rejected_token_fails_the_run_with_no_proposals(tmp_path: Path) -> None:
    google = FakeGoogle(unread_reply=(401, {"error": {"status": "UNAUTHENTICATED"}}))
    world = TriageWorld(tmp_path, google=google)
    report = run_triage(world.gmail, world.setup)
    assert report.state is State.FAILED
    assert report.error == "TokenRevokedError"
    assert report.outcomes == ()


def test_only_max_messages_are_read_and_the_report_says_there_is_more(tmp_path: Path) -> None:
    google = FakeGoogle().add_messages(*[message_resource(f"m{i}", body="B") for i in range(5)])
    google.unread_reply = unread_ok("m0", "m1", "m2", "m3", "m4", more=True)
    world = TriageWorld(tmp_path, google=google, decide=decide_world(NEWS, NEWS), max_messages=2)
    report = run_triage(world.gmail, world.setup)
    assert [o.message_id for o in report.outcomes] == ["m0", "m1"]
    assert report.more_unread
    assert "maxResults=2" in google.requests[0].url


def test_max_messages_must_be_a_whole_number_gmail_can_list(tmp_path: Path) -> None:
    world = TriageWorld(tmp_path)
    for bad in (0, -1, True, 1.5, MAX_UNREAD + 1):
        with pytest.raises(ValueError, match="max_messages"):
            type(world.setup)(
                decisions=world.setup.decisions,
                summarizer=world.setup.summarizer,
                store=world.setup.store,
                max_messages=bad,  # type: ignore[arg-type]
            )


def test_allow_records_the_choice_and_triggers_no_gmail_call(tmp_path: Path) -> None:
    world = TriageWorld(tmp_path, decide=decide_world(NEEDS, NEWS, NEWS, NEWS))
    world.summarizer.script(summary("x", "y"))
    report = run_triage(world.gmail, world.setup)
    (outcome,) = report.proposals
    seen = len(world.google.requests)

    world.admin.service.decide(str(outcome.task_id), Choice.APPROVE, report.request_id)

    assert len(world.google.requests) == seen
    assert world.admin.service.overview()["needs_you_count"] == 0


# ---- nothing sends, deletes, labels, or drafts ------------------------------------------------


def test_the_run_makes_only_read_requests_to_the_messages_endpoint(tmp_path: Path) -> None:
    world = TriageWorld(tmp_path, decide=decide_world(NEEDS, NEWS, SUSPECT, OTHER))
    world.summarizer.script(*[summary("x", "y")] * 3)
    run_triage(world.gmail, world.setup)
    assert {r.method for r in world.google.requests} == {"GET"}
    paths = {r.url.partition("?")[0] for r in world.google.requests}
    assert paths <= {
        "https://gmail.googleapis.com/gmail/v1/users/me/messages",
        *(f"https://gmail.googleapis.com/gmail/v1/users/me/messages/m{i}" for i in range(1, 5)),
    }
    assert all("/modify" not in p and "/send" not in p and "/trash" not in p for p in paths)
    assert all(not r.form for r in world.google.requests)  # no request body


WRITE_WORDS = {"send", "trash", "delete", "modify", "draft", "drafts", "label", "insert", "batch"}
NETWORK_MODULES = {
    "back_office.gmail.http",
    "back_office.gmail.oauth",
    "back_office.gmail.storage",
    "back_office.adapter",
    "http",
    "urllib",
    "socket",
    "requests",
    "httpx",
}


def source_files() -> list[Path]:
    package = Path(triage_package.__file__).parent
    return [*sorted(package.glob("*.py")), package.parent / "tools" / "gmail_tools.py"]


def test_no_triage_or_tool_code_names_a_write_call_or_touches_the_network_directly() -> None:
    for path in source_files():
        tree = ast.parse(path.read_text("utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute | ast.Name | ast.FunctionDef):
                name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")
                name = name or getattr(node, "name", "")
                words = set(re.sub(r"([a-z])([A-Z])", r"\1_\2", name).lower().split("_"))
                assert not words & WRITE_WORDS, f"{path.name}: {name} looks like a write"
            if isinstance(node, ast.Import):
                assert not {a.name for a in node.names} & NETWORK_MODULES, path.name
            if isinstance(node, ast.ImportFrom):
                assert node.module not in NETWORK_MODULES, f"{path.name} imports {node.module}"


def test_the_only_gmail_client_calls_the_workflow_makes_are_the_two_reads() -> None:
    tree = ast.parse((Path(triage_package.__file__).parent / "workflow.py").read_text("utf-8"))
    called = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "gmail"
    }
    assert called == {"unread", "message"}


# ---- what may leave this machine --------------------------------------------------------------


def test_mail_text_is_never_logged_or_put_in_the_report(tmp_path: Path) -> None:
    world = TriageWorld(tmp_path, decide=decide_world(NEEDS, NEWS, SUSPECT, OTHER))
    world.summarizer.script(*[summary("s", "q")] * 3)
    report = run_triage(world.gmail, world.setup)
    everything = world.decide.logger.records
    records = [r for r in everything if r.step_type is StepType.DECISION]
    assert len(records) == 4
    assert all(r.status is StepStatus.OK for r in records)
    # The three proposals each wrote one terminal record, and nothing else was logged.
    assert [r.step_type for r in everything].count(StepType.TERMINAL) == 3
    assert len(everything) == 7
    logged = "\n".join(r.to_json() for r in everything) + repr(report)
    for canary in ("Please reply by", "Send the code", "Design Weekly", "pat@sender.example"):
        assert canary not in logged
    assert {r.request_id for r in records} == {report.request_id}
    assert [r.step for r in records] == [1, 2, 3, 4]
    assert {r.agent for r in records} == {"triage"}


def test_the_content_decide_sees_carries_the_account_and_label_ids_from_the_api(
    tmp_path: Path,
) -> None:
    decide = DecideWorld(
        local=[answer(NEWS, 0.9)],
        cloud=[answer(NEWS, 0.95)],
        sources=[entry(ACCOUNT)],
    )
    world = TriageWorld(
        tmp_path,
        google=FakeGoogle().add_messages(
            message_resource("m1", subject="From: spoof", labels=("INBOX", "UNREAD", "Label_9"))
        ),
        decide=decide,
    )
    run_triage(world.gmail, world.setup)
    assert decide.cloud is not None
    assert decide.cloud.sources == [mail_source(ACCOUNT, "INBOX", "UNREAD", "Label_9")]
    assert decide.local.requests == []  # the cloud answered; this is the switch working as built
    assert decide.logger.records[0].output["cloud_send"] == SendReason.ALLOWED_ACCOUNT.value


def test_with_the_switch_off_by_default_nothing_goes_to_the_cloud_backend(
    tmp_path: Path,
) -> None:
    decide = DecideWorld(local=[answer(NEWS, 0.9)] * 4, cloud=[], enabled=False)
    world = TriageWorld(tmp_path, decide=decide)
    run_triage(world.gmail, world.setup)
    assert decide.cloud is not None
    assert decide.cloud.requests == []
    assert len(decide.local.requests) == 4


def test_a_source_not_switched_on_is_decided_locally(tmp_path: Path) -> None:
    decide = DecideWorld(local=[answer(NEWS, 0.9)] * 4, cloud=[], sources=[entry("work")])
    world = TriageWorld(tmp_path, decide=decide)
    run_triage(world.gmail, world.setup)
    assert decide.cloud is not None
    assert decide.cloud.requests == []


# ---- the account is the mailbox the client proved, never a separate label ---------------------


def test_work_mail_is_never_sent_as_personal_whatever_client_the_caller_holds(
    tmp_path: Path,
) -> None:
    """The review's failure scenario: the cloud is switched on for `personal` only, and the
    caller holds a client that opened the `work` mailbox (a lookup by the wrong key, or a zipped
    list out of order). There is no label to pass, so the work mail is sourced as `work`, the
    switch says no, and it is decided on this machine."""
    decide = DecideWorld(local=[answer(NEWS, 0.9)] * 4, cloud=[], sources=[entry(ACCOUNT)])
    world = TriageWorld(tmp_path, decide=decide)
    work = open_mailbox(
        two_accounts(world.google), "work", email=WORK_EMAIL, refresh_token=WORK_REFRESH_TOKEN
    )

    report = run_triage(work, world.setup)

    assert decide.cloud is not None
    assert decide.cloud.requests == []
    assert len(decide.local.requests) == 4
    decisions = [r for r in decide.logger.records if r.step_type is StepType.DECISION]
    # The local model is never told the source: each DECISION record names the one decide judged.
    sourced = {"account": "work", "address": WORK_EMAIL, "labels": ["INBOX", "UNREAD"]}
    assert [(r.input["source"], r.output["backend"]) for r in decisions] == [(sourced, "local")] * 4
    assert {r.output["cloud_send"] for r in decisions} == {SendReason.NOT_LISTED.value}
    assert report.account == "work"


def test_a_work_sign_in_relabelled_as_personal_never_sends_work_mail_to_the_cloud(
    tmp_path: Path,
) -> None:
    """Opus review gap A: `connect` proved the token opens the mailbox at `token.email`, then
    bound `token.account`, and nothing tied the two together but where the token came from. A
    work sign-in relabelled `personal` (with `dataclasses.replace`, or built by hand) opened the
    work mailbox as `personal`, and with the cloud on for `personal` only, work mail went to the
    cloud backend. A label alone must never be enough to make mail `personal`."""
    decide = DecideWorld(
        local=[answer(NEWS, 0.9)] * 4, cloud=[answer(NEWS, 0.9)] * 4, sources=[entry(ACCOUNT)]
    )
    world = TriageWorld(tmp_path, decide=decide)
    google = two_accounts(world.google)
    config = make_gmail_config(tmp_path)
    write_token(config, account="work", email=WORK_EMAIL, refresh_token=WORK_REFRESH_TOKEN)
    work = SecretsStore(config.secrets_dir).load_token("work")
    http = GoogleHttp(google, lambda *args: None)
    client = ClientInfo(CLIENT_ID, Secret(CLIENT_SECRET))
    forgeries = [
        lambda: replace(work, account=ACCOUNT),  # type: ignore[call-arg]
        lambda: StoredToken(  # type: ignore[call-arg]
            ACCOUNT, work.email, work.refresh_token, work.scopes, work.issued_at
        ),
    ]

    def triage_as_personal(forge: Callable[[], StoredToken]) -> None:
        gmail, _ = connect(http, client, forge())
        run_triage(gmail, world.setup)

    for forge in forgeries:
        with pytest.raises((TypeError, ValueError)):
            triage_as_personal(forge)
    assert decide.cloud is not None
    assert decide.cloud.requests == []


def test_a_work_sign_in_recorded_as_personal_in_a_fresh_folder_sends_nothing_to_the_cloud(
    tmp_path: Path,
) -> None:
    """Review finding on gap A: the label was still the caller's to choose. `record_sign_in` is
    public and a secrets store can be made on any folder, so the work sign-in recorded under
    the label `personal` in a fresh folder is a genuine `StoredToken`, and `connect` opens the
    work mailbox with it. While the switch was keyed on the label, that sent work mail to the
    cloud backend as `personal`. The switch names the personal mailbox's address, and the work
    mailbox's address, which Google proves, is not it."""
    decide = DecideWorld(
        local=[answer(NEWS, 0.9)] * 4, cloud=[answer(NEWS, 0.9)] * 4, sources=[entry(ACCOUNT)]
    )
    world = TriageWorld(tmp_path, decide=decide)
    google = two_accounts(world.google)
    config = make_gmail_config(tmp_path)
    write_token(config, account="work", email=WORK_EMAIL, refresh_token=WORK_REFRESH_TOKEN)
    work = SecretsStore(config.secrets_dir).load_token("work")
    fresh = tmp_path / "fresh-secrets"
    fresh.mkdir(mode=0o700)
    relabelled = SecretsStore(fresh).record_sign_in(
        ACCOUNT, work.email, work.refresh_token, work.scopes, work.issued_at
    )
    client = ClientInfo(CLIENT_ID, Secret(CLIENT_SECRET))
    gmail, _ = connect(GoogleHttp(google, lambda *args: None), client, relabelled)
    assert (gmail.account, gmail.address) == (ACCOUNT, WORK_EMAIL)

    report = run_triage(gmail, world.setup)

    assert report.state is State.DONE
    assert decide.cloud is not None
    assert decide.cloud.requests == []
    assert decide.cloud.permits == []
    assert len(decide.local.requests) == 4
    decisions = [r for r in decide.logger.records if r.step_type is StepType.DECISION]
    assert [(r.input["source"]["address"], r.output["backend"]) for r in decisions] == [
        (WORK_EMAIL, "local")
    ] * 4
    assert {r.output["cloud_send"] for r in decisions} == {SendReason.NOT_LISTED.value}


def test_the_personal_mailbox_is_sent_whatever_label_its_sign_in_has(tmp_path: Path) -> None:
    """The other half of the same rule: the label is a display name, so the mailbox the switch
    names by address is covered even when its sign-in is labelled something else."""
    decide = DecideWorld(local=[], cloud=[answer(NEWS, 0.9)] * 4, sources=[entry(ACCOUNT)])
    world = TriageWorld(tmp_path, decide=decide)
    home = open_mailbox(world.google, "home")  # the personal mailbox, under another label

    run_triage(home, world.setup)

    assert decide.cloud is not None
    assert len(decide.cloud.requests) == 4
    assert {s.address for s in decide.cloud.sources} == {address_of(ACCOUNT)}
    assert decide.local.requests == []


def test_run_triage_takes_no_account_label_and_refuses_a_client_connect_did_not_open(
    tmp_path: Path,
) -> None:
    assert list(inspect.signature(run_triage).parameters) == ["gmail", "setup"]
    world = TriageWorld(tmp_path)

    class LookAlike:
        account = ACCOUNT

        def __getattr__(self, name: str) -> object:
            return getattr(world.gmail, name)

    with pytest.raises(TypeError, match="connect"):
        run_triage(LookAlike(), world.setup)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        run_triage(world.gmail, ACCOUNT, world.setup)  # type: ignore[call-arg, arg-type]
    assert world.google.requests == []
