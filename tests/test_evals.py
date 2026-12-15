"""Stage 4: the triage eval, its metrics, comparisons, and the release gate, with fakes only."""

import csv
import io
import json
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from hugo import legacy
from hugo.brain.mailstate import SenderHistory, messages
from hugo.brain.store import Actor, Brain, LessonStatus
from hugo.evals.dataset import EvalError, legacy_fingerprints, load_eval_set
from hugo.evals.gate import compare, gate
from hugo.evals.metrics import compute_metrics, hidden_from_owner
from hugo.evals.report import confusion_table, gate_report, label_table, run_report
from hugo.evals.run import (
    answer_key,
    answer_key_sha256,
    baseline_run,
    load_run,
    prompt_hash,
    rescore,
    run_eval,
    save_run,
    set_baseline,
)
from hugo.mail.message import parse_message
from hugo.model.backends import make_backend
from hugo.model.client import ModelClient
from hugo.model.trace import TraceWriter
from hugo.skills.loader import Skill, load_skill
from hugo.triage.export import CSV_COLUMNS
from hugo.triage.pipeline import INBOX_DESTINATIONS, RESCUED
from hugo.triage.signals import model_input, signals_for, signals_record
from tests.fakes import TEST_KEY, FakeOllama, model_config
from tests.mail_fakes import raw_email

REPO_SKILLS = Path(__file__).resolve().parents[1] / "skills"


@dataclass(frozen=True)
class Row:
    raw: bytes
    label: str
    in_spam: bool = False
    wrote: int | None = 0
    received: int | None = 3


BILL = Row(raw_email(message_id="<bill@power.example>"), "receipts_bills")
FRIEND = Row(
    raw_email(sender="Sam <sam@mail.example>", subject="Dinner Friday?", message_id="<s1@m>"),
    "personal",
    wrote=2,
)
BOSS = Row(
    raw_email(sender="Lee <lee@work.example>", subject="Contract due Friday", message_id="<l@w>"),
    "important",
)
NEWSLETTER = Row(
    raw_email(
        sender="Garden <writer@garden.substack.com>",
        subject="Issue 112",
        headers={"List-Unsubscribe": "<https://garden.substack.com/u>"},
        message_id="<n@s>",
    ),
    "newsletter",
)
SPAM_FRIEND = Row(
    raw_email(sender="Sam <sam@mail.example>", subject="Photos", message_id="<s2@m>"),
    "personal",
    in_spam=True,
    wrote=2,
)
PROMO = Row(
    raw_email(sender="Shop <deals@shop.example>", subject="50% off", message_id="<p@s>"),
    "promo",
)
ROWS = [BILL, FRIEND, BOSS, NEWSLETTER, SPAM_FRIEND, PROMO]
# The newsletter is settled by code, so the model answers the other five, in order.
RIGHT = ["receipts_bills", "personal", "important", "personal", "promo"]


def write_eval_set(eval_dir: Path, rows: list[Row], *, bom: bool = True) -> list[str]:
    """`emails.csv` and `emails.jsonl` as `hugo mail export` writes them, labels filled in."""
    eval_dir.mkdir(parents=True, exist_ok=True)
    table = io.StringIO()
    writer = csv.writer(table)
    writer.writerow(CSV_COLUMNS)
    ids: list[str] = []
    with (eval_dir / "emails.jsonl").open("w", encoding="utf-8") as inputs:
        for uid, row in enumerate(rows, 101):
            message = parse_message(row.raw)
            history = SenderHistory(message.sender_address, row.wrote, row.received, "now")
            signals = signals_for(message, history, in_spam=row.in_spam)
            payload = model_input(message, signals)
            item_id = f"yahoo:{'Bulk' if row.in_spam else 'INBOX'}:1717:{uid}"
            ids.append(item_id)
            writer.writerow(
                [item_id, "inbox", "", payload["from"], payload["subject"], "", row.label]
            )
            record = {
                "id": item_id,
                "in_spam": row.in_spam,
                "sender": message.sender_address,
                "signals": signals_record(signals),
                "input": payload,
            }
            inputs.write(json.dumps(record) + "\n")
    (eval_dir / "emails.csv").write_text(table.getvalue(), encoding="utf-8-sig" if bom else "utf-8")
    return ids


@dataclass
class World:
    tmp_path: Path
    brain: Brain
    skill: Skill

    @property
    def eval_dir(self) -> Path:
        return self.tmp_path / "eval"

    def run(self, answers: list[str], *, keys: int = 0, name: str = "") -> dict[str, Any]:
        fake = FakeOllama(answers=[json.dumps({"label": a}) for a in answers])
        model = ModelClient(
            make_backend(model_config(fake, name=fake.name)),
            max_retries=2,
            boundary_key=TEST_KEY,
            brain=self.brain,
            traces=TraceWriter(self.tmp_path / "traces"),
        )
        record = run_eval(
            self.brain,
            model,
            self.skill,
            load_eval_set(self.eval_dir),
            name=name,
            think=None,
            keys=keys,
        )
        assert fake.answers == [], "the model was asked less often than the test scripted"
        save_run(self.eval_dir, record)
        return record


@pytest.fixture
def world(tmp_path: Path) -> World:
    write_eval_set(tmp_path / "eval", ROWS)
    return World(
        tmp_path, Brain.open(tmp_path / "state.db"), load_skill(REPO_SKILLS, "yahoo-triage")
    )


# --- the eval set --------------------------------------------------------------------------


def test_the_eval_set_reads_excel_csv_and_skips_blank_labels(tmp_path: Path) -> None:
    ids = write_eval_set(tmp_path, [BILL, Row(FRIEND.raw, ""), Row(BOSS.raw, " Important ")])
    eval_set = load_eval_set(tmp_path)
    assert [e.id for e in eval_set.emails] == [ids[0], ids[2]]
    assert [e.expected for e in eval_set.emails] == ["receipts_bills", "important"]
    assert eval_set.skipped == 1
    assert eval_set.emails[1].display_subject == "Contract due Friday"


def test_an_extra_topic_column_is_kept_out_of_the_answer_key(tmp_path: Path) -> None:
    write_eval_set(tmp_path, [BILL, BOSS])
    before = answer_key_sha256(answer_key(load_eval_set(tmp_path)))
    path = tmp_path / "emails.csv"
    rows = list(csv.reader(io.StringIO(path.read_text(encoding="utf-8-sig"), newline="")))
    rows[0].append("topic")
    rows[1].append("")
    rows[2].append("work")
    table = io.StringIO()
    csv.writer(table).writerows(rows)
    path.write_text(table.getvalue(), encoding="utf-8")
    eval_set = load_eval_set(tmp_path)
    assert [e.expected for e in eval_set.emails] == ["receipts_bills", "important"]
    assert answer_key_sha256(answer_key(eval_set)) == before


def test_an_unknown_label_is_refused_with_its_row_id(tmp_path: Path) -> None:
    ids = write_eval_set(tmp_path, [BILL, Row(BOSS.raw, "urgent")])
    with pytest.raises(EvalError, match=rf"row 3 \({ids[1]}\): unknown label 'urgent'"):
        load_eval_set(tmp_path)


def test_a_labelled_id_without_a_model_input_is_refused(tmp_path: Path) -> None:
    ids = write_eval_set(tmp_path, [BILL, BOSS])
    lines = (tmp_path / "emails.jsonl").read_text().splitlines()
    (tmp_path / "emails.jsonl").write_text(lines[0] + "\n")
    with pytest.raises(EvalError, match=rf"{ids[1]}.*no model input"):
        load_eval_set(tmp_path)


def test_an_old_export_without_signals_is_refused(tmp_path: Path) -> None:
    write_eval_set(tmp_path, [BILL])
    record = json.loads((tmp_path / "emails.jsonl").read_text())
    del record["signals"]
    (tmp_path / "emails.jsonl").write_text(json.dumps(record) + "\n")
    with pytest.raises(EvalError, match=r"no signals.*merge them back by id"):
        load_eval_set(tmp_path)


# --- a run, through the production path -----------------------------------------------------


def test_a_run_scores_every_labelled_email_the_production_way(world: World) -> None:
    record = world.run(RIGHT, name="first")
    by_id = {r["id"]: r for r in record["emails"]}
    results = list(by_id.values())
    assert [r["label"] for r in results] == [r.label for r in ROWS]
    newsletter = results[3]
    assert (newsletter["decided_by"], newsletter["model_asked"], newsletter["attempts"]) == (
        "code",
        False,
        0,
    )
    assert results[4]["planned_folder"] == "Hugo/Rescued"  # personal found in spam
    assert results[0]["model_attempts"][0]["completion_tokens"] == 12
    m = record["metrics"]
    assert (m["correct"], m["emails"], m["missed_important"], m["hidden_from_owner"]) == (
        6,
        6,
        0,
        0,
    )
    assert record["model"]["thinking"] is False
    assert record["skill"]["version"] == world.skill.version
    assert len(record["skill"]["sha256"]) == 64
    assert record["prompt_sha256"] == prompt_hash(world.skill)
    assert set(record["git"]) == {"commit", "dirty"}
    assert messages(world.brain) == []  # the eval never writes the message ledger


def test_a_run_records_the_memory_the_gate_retrieved(world: World) -> None:
    with world.brain.run("cli", dry_run=False) as run:
        fact = world.brain.state_fact(run, "Lee is my manager.", scope="sender:lee@work.example")
    record = world.run(RIGHT)
    assert record["memory"]["facts"] == [fact]
    boss = record["emails"][2]
    assert boss["memory"]["facts"] == [fact]


def test_a_promoted_rule_changes_a_label_but_the_eval_never_counts_it_fired(
    world: World,
) -> None:
    with world.brain.run("cli", dry_run=False) as run:
        lesson = world.brain.add_candidate_lesson(
            run,
            "Mail from the shop is a newsletter.",
            scope="sender:deals@shop.example",
            produced_by="test",
            run_ids=[run.id],
            rule={"type": "sender_label", "label": "newsletter"},
        )
        world.brain.promote_lesson(run, lesson, approved_by=Actor.OWNER)
    record = world.run(RIGHT)
    # The model is still asked, and code changes its promo to the rule's label.
    assert record["emails"][5]["label"] == "newsletter"
    assert record["emails"][5]["decided_by"] == "code"
    assert record["emails"][5]["model_asked"] is True
    assert record["memory"]["rule_lessons"] == [lesson]
    (promoted,) = world.brain.lessons(statuses=(LessonStatus.PROMOTED,))
    assert promoted.fired_count == 0


def test_an_important_rule_is_not_applied_when_authentication_is_unknown(world: World) -> None:
    # The eval set keeps no Authentication-Results, so a rule that could keep mail out of
    # Hugo/Review leaves the email to the model.
    with world.brain.run("cli", dry_run=False) as run:
        lesson = world.brain.add_candidate_lesson(
            run,
            "Mail from Lee is important.",
            scope="sender:lee@work.example",
            produced_by="test",
            run_ids=[run.id],
            rule={"type": "sender_label", "label": "important"},
        )
        world.brain.promote_lesson(run, lesson, approved_by=Actor.OWNER)
    record = world.run(RIGHT)
    assert record["emails"][2]["decided_by"] == "model"


def test_the_saved_run_is_owner_only_and_holds_no_email_text(world: World) -> None:
    record = world.run(RIGHT)
    path = world.eval_dir / "runs" / f"{record['id']}.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    text = path.read_text()
    for private in ("Contract due Friday", "lee@work.example", "Dinner Friday?"):
        assert private not in text
    assert load_run(world.eval_dir, record["id"]) == record


# --- metrics ----------------------------------------------------------------------------------


def test_missed_and_hidden_mail_are_counted(world: World) -> None:
    # The bill is called spam (Hugo/Review, but the owner need not see a bill), Sam's dinner is
    # called a newsletter (hidden in Hugo/Newsletters), Lee's contract is called spam (missed,
    # and hidden in Hugo/Review), and Sam's photos in the spam folder are called promo, which
    # stays there: hidden too.
    record = world.run(["spam", "newsletter", "spam", "promo", "promo"])
    m = record["metrics"]
    assert (m["correct"], m["important"], m["missed_important"]) == (2, 1, 1)
    assert (m["must_reach_owner"], m["hidden_from_owner"]) == (3, 3)
    assert m["confusion"]["important"] == {"spam": 1}
    assert m["confusion"]["personal"] == {"newsletter": 1, "promo": 1}


def test_an_answer_that_fails_every_check_in_the_spam_folder_is_hidden(world: World) -> None:
    # Sam is a contact, so "spam" fails its check every time and the email needs the owner, which
    # leaves it in the spam folder.
    record = world.run(["receipts_bills", "personal", "important", "spam", "spam", "spam", "promo"])
    photos = record["emails"][4]
    assert (photos["status"], photos["failed_checks"], photos["planned_folder"]) == (
        "needs_owner",
        3,
        None,
    )
    m = record["metrics"]
    assert (m["needs_owner"], m["failed_checks"], m["hidden_from_owner"]) == (1, 3, 1)
    assert m["confusion"]["personal"] == {"personal": 1, "needs_owner": 1}


@pytest.mark.parametrize(
    ("in_spam", "planned", "hidden"),
    [
        *((False, folder, True) for folder in sorted(set(INBOX_DESTINATIONS.values()))),
        (False, None, False),  # stays in the inbox
        (True, RESCUED, False),  # taken out of the spam folder into the inbox's reach
        (True, None, True),  # left in the spam folder
    ],
)
def test_important_or_personal_mail_is_hidden_anywhere_but_the_inbox_or_rescued(
    in_spam: bool, planned: str | None, hidden: bool
) -> None:
    for expected in ("important", "personal"):
        result = _result(expected, "promo") | {"in_spam": in_spam, "planned_folder": planned}
        assert hidden_from_owner(result) is hidden
    other = _result("promo", "spam") | {"in_spam": in_spam, "planned_folder": planned}
    assert hidden_from_owner(other) is False


def test_accuracy_has_a_wilson_interval_and_times_add_up() -> None:
    results = [_result("promo", "promo"), _result("spam", "promo"), _result("spam", "spam")]
    m = compute_metrics(results, total_seconds=3.0)
    assert m["accuracy"] == pytest.approx(2 / 3)
    assert 0 < m["accuracy_low"] < 2 / 3 < m["accuracy_high"] < 1
    assert m["seconds_per_email"] == pytest.approx(1.0)
    assert m["output_tokens_per_s"] == pytest.approx(60.0)


def test_a_label_without_examples_or_predictions_is_never_a_perfect_score() -> None:
    results = [_result("promo", "promo"), _result("spam", "cold_outreach")]
    lines = label_table(compute_metrics(results, 1.0)["per_label"])
    cold = next(line for line in lines if line.startswith("cold_outreach"))
    assert "0/1 = 0.0%" in cold
    assert "no examples" in cold
    important = next(line for line in lines if line.startswith("important"))
    assert "none predicted" in important
    assert "no examples" in important
    assert "100" not in important


def test_the_confusion_matrix_has_a_row_per_label() -> None:
    results = [_result("promo", "promo"), _result("spam", None, status="needs_owner")]
    lines = confusion_table(compute_metrics(results, 1.0)["confusion"], "the owner")
    assert "needs" in lines[1]
    spam = next(line for line in lines if line.startswith("spam"))
    assert spam.split() == ["spam", ".", ".", ".", ".", ".", ".", ".", ".", ".", "1", "1"]


def _result(expected: str, label: str | None, *, status: str = "labelled") -> dict[str, Any]:
    attempt = {
        "prompt_tokens": 10,
        "completion_tokens": 6,
        "prompt_ms": 10.0,
        "generation_ms": 100.0,
    }
    return {
        "id": f"{expected}-{label}",
        "expected": expected,
        "in_spam": False,
        "label": label,
        "status": status,
        "decided_by": "model" if label else "none",
        "planned_folder": None,
        "failed_checks": 0,
        "model_attempts": [attempt],
    }


# --- compare and the gate -------------------------------------------------------------------


def test_compare_pairs_the_runs_and_lists_every_changed_email(world: World) -> None:
    a = world.run(RIGHT, name="a")
    b = world.run(["receipts_bills", "personal", "promo", "personal", "promo"], name="b")
    comparison = compare(a, b)
    assert comparison.paired.cases == 6
    assert (comparison.paired.a_better, comparison.paired.b_better) == (1, 0)
    assert [(c.expected, c.a, c.b) for c in comparison.changed] == [
        ("important", "important", "promo")
    ]


def test_the_gate_passes_a_run_that_is_no_worse(world: World) -> None:
    baseline = world.run(RIGHT, name="base")
    set_baseline(world.eval_dir, "base")
    assert baseline_run(world.eval_dir)["id"] == baseline["id"]
    assert gate(baseline, world.run(RIGHT)).passed


WRONG_BILL = ["promo", "personal", "important", "personal", "promo"]


@pytest.mark.parametrize(
    ("baseline", "candidate", "failing"),
    [
        # The promo is called spam: one fewer right, nothing important missed or hidden.
        (RIGHT, ["receipts_bills", "personal", "important", "personal", "spam"], "accuracy"),
        # The bill is fixed but Lee's contract is called personal: as many right as the
        # baseline, and nothing hidden, but an important email is missed.
        (
            WRONG_BILL,
            ["receipts_bills", "personal", "personal", "personal", "promo"],
            "missed_important",
        ),
        # The bill is fixed but Sam's photos are called promo, so they stay in the spam
        # folder: as many right, nothing important missed, but personal mail is hidden.
        (
            WRONG_BILL,
            ["receipts_bills", "personal", "important", "promo", "promo"],
            "hidden_from_owner",
        ),
    ],
)
def test_the_gate_fails_on_each_rule(
    world: World, baseline: list[str], candidate: list[str], failing: str
) -> None:
    result = gate(world.run(baseline), world.run(candidate))
    assert not result.passed
    assert [r.name.split()[0] for r in result.rules if not r.passed] == [failing]


def test_runs_on_different_labelled_emails_are_refused(world: World) -> None:
    baseline = world.run(RIGHT)
    write_eval_set(world.eval_dir, ROWS[:-1])
    fewer = world.run(RIGHT[:-1])
    with pytest.raises(EvalError, match="only in"):
        gate(baseline, fewer)
    write_eval_set(world.eval_dir, [*ROWS[:-1], Row(PROMO.raw, "spam")])
    relabelled = world.run(["receipts_bills", "personal", "important", "personal", "spam"])
    with pytest.raises(EvalError, match="labelled differently"):
        compare(baseline, relabelled)
    write_eval_set(world.eval_dir, [*ROWS[:-1], Row(PROMO.raw, "promo", received=40)])
    new_input = world.run(RIGHT)
    with pytest.raises(EvalError, match="different model input"):
        gate(baseline, new_input)


# --- flips under other boundary keys --------------------------------------------------------


def test_extra_keys_rerun_model_decisions_and_report_flips(world: World) -> None:
    # Five model decisions, then two extra keys each: only Lee's contract flips, once.
    extra = ["receipts_bills"] * 2 + ["personal"] * 2 + ["important", "promo"]
    extra += ["personal"] * 2 + ["promo"] * 2
    record = world.run(RIGHT + extra, keys=2)
    flips = record["flips"]
    assert (flips["keys"], flips["emails"]) == (2, 5)
    assert flips["flipped"] == [
        {"id": record["emails"][2]["id"], "outcome": "important", "others": ["important", "promo"]}
    ]
    assert flips["rate"] == pytest.approx(1 / 5)
    assert record["metrics"]["correct"] == 6  # extra answers never count
    saved = (world.eval_dir / "runs" / f"{record['id']}.json").read_text()
    assert TEST_KEY.reveal() not in saved


def test_the_report_lists_wrong_important_and_personal_mail(world: World) -> None:
    record = world.run(["receipts_bills", "newsletter", "spam", "personal", "promo"])
    eval_set = load_eval_set(world.eval_dir)
    display = {e.id: (e.display_from, e.display_subject) for e in eval_set.emails}
    text = "\n".join(run_report(record, display, "Sam"))
    assert "important or personal emails Hugo got wrong: 2" in text
    assert "Contract due Friday" in text
    assert "Hugo/Review" in text


# --- runs saved before the owner became a role -----------------------------------------------

OLD_NAMES = {new: old for old, new in legacy.KEYS.items()}
OLD_VALUES = {new: old for old, new in legacy.VALUES.items()}


def save_as_format_1(world: World, record: dict[str, Any], run_id: str) -> Path:
    """`record` as Hugo saved runs before the rename: old names, and input hashes taken over
    the old field names of `emails.jsonl` as it is now."""
    old_hashes = {item_id: old for item_id, (old, _) in legacy_fingerprints(world.eval_dir).items()}
    metrics = {OLD_NAMES.get(key, key): value for key, value in record["metrics"].items()}
    metrics["confusion"] = {
        label: {OLD_NAMES.get(key, key): n for key, n in row.items()}
        for label, row in record["metrics"]["confusion"].items()
    }
    old = {
        **record,
        "format": 1,
        "id": run_id,
        "emails": [
            {
                **email,
                "status": OLD_VALUES.get(email["status"], email["status"]),
                "input_sha256": old_hashes[email["id"]],
            }
            for email in record["emails"]
        ],
        "metrics": metrics,
    }
    path = world.eval_dir / "runs" / f"{run_id}.json"
    path.write_text(json.dumps(old), encoding="utf-8")
    return path


NEEDS_OWNER_ON_PROMO = ["receipts_bills", "personal", "important", "personal", "x", "x", "x"]


def test_a_format_1_run_is_read_with_todays_names_and_never_rewritten(world: World) -> None:
    current = world.run(NEEDS_OWNER_ON_PROMO)
    path = save_as_format_1(world, current, "run-old")
    on_disk = path.read_bytes()
    assert legacy.OLD_NEEDS_OWNER in on_disk.decode()
    loaded = load_run(world.eval_dir, "run-old")
    assert loaded["metrics"] == current["metrics"]
    assert [e["status"] for e in loaded["emails"]] == [e["status"] for e in current["emails"]]
    assert [e["input_sha256"] for e in loaded["emails"]] == [
        e["input_sha256"] for e in current["emails"]
    ]
    assert "needs" in "\n".join(run_report(loaded, {}, "the owner"))
    assert path.read_bytes() == on_disk


def test_the_gate_and_compare_accept_a_format_1_baseline_on_the_same_inputs(
    world: World,
) -> None:
    save_as_format_1(world, world.run(RIGHT), "run-old")
    set_baseline(world.eval_dir, "run-old")
    baseline = baseline_run(world.eval_dir)
    candidate = world.run(RIGHT)
    assert gate(baseline, candidate).passed
    assert compare(baseline, candidate).changed == ()


def test_a_format_1_run_on_another_input_is_still_refused(world: World) -> None:
    save_as_format_1(world, world.run(RIGHT), "run-old")
    write_eval_set(world.eval_dir, [*ROWS[:-1], Row(PROMO.raw, "promo", received=40)])
    with pytest.raises(EvalError, match="1 email\\(s\\) with a different model input"):
        gate(load_run(world.eval_dir, "run-old"), world.run(RIGHT))


# --- re-scoring against the current answer key ------------------------------------------------


def test_relabelled_emails_rescore_old_runs_without_rerunning_or_editing_them(
    world: World,
) -> None:
    # Sam's photos (in spam) were answered promo; the owner now calls that email promo too.
    old = world.run(["receipts_bills", "personal", "important", "promo", "promo"], name="old")
    path = world.eval_dir / "runs" / f"{old['id']}.json"
    on_disk = path.read_bytes()
    write_eval_set(
        world.eval_dir, [*ROWS[:4], Row(SPAM_FRIEND.raw, "promo", in_spam=True, wrote=2), PROMO]
    )
    new = world.run(["receipts_bills", "personal", "important", "promo", "promo"], name="new")
    with pytest.raises(EvalError, match="labelled differently"):
        gate(old, new)
    key = answer_key(load_eval_set(world.eval_dir))
    rescored = rescore(load_run(world.eval_dir, "old"), key)
    assert rescored["metrics"]["correct"] == 6
    assert old["metrics"]["correct"] == 5
    assert rescored["answer_key"] == new["answer_key"] == answer_key_sha256(key)
    assert old["answer_key"] != new["answer_key"]
    assert gate(rescored, rescore(new, key)).passed
    assert path.read_bytes() == on_disk


def test_rescoring_leaves_out_emails_no_longer_labelled(world: World) -> None:
    record = world.run(RIGHT)
    key = answer_key(load_eval_set(world.eval_dir))
    del key[record["emails"][0]["id"]]
    assert rescore(record, key)["metrics"]["emails"] == 5
    with pytest.raises(EvalError, match="none of the emails"):
        rescore(record, {})


def test_the_gate_report_names_the_answer_key_it_used(world: World) -> None:
    record = world.run(RIGHT)
    lines = gate_report(gate(record, record), 6, record["answer_key"], "dev")
    assert f"answer key {record['answer_key'][:8]}" in lines[0]
