"""Stage 5: the owner's corrections, candidate lessons, rules, replay, promotion and pruning."""

import json
from pathlib import Path

import pytest

from hugo.brain.db import BrainError
from hugo.brain.mirror import render
from hugo.brain.store import Actor, Lesson, LessonKind, LessonStatus
from hugo.evals.dataset import load_eval_set
from hugo.evals.gate import gate
from hugo.evals.run import run_eval
from hugo.learn.corrections import (
    CorrectionError,
    ReviewItem,
    correct,
    corrections,
    latest_triage_run,
    parse_batch,
    review_items,
)
from hugo.learn.detect import scan_corrections
from hugo.learn.lessons import (
    contradictions,
    promote,
    provenance,
    prunable,
    update_candidates,
)
from hugo.learn.replay import dev_changes, ledger_changes, record_replay
from hugo.mail.message import parse_message
from hugo.triage.rules import apply_rule
from tests.mail_fakes import raw_email
from tests.test_evals import RIGHT, ROWS, write_eval_set
from tests.test_triage_pipeline import World, make_world

POWER = "billing@power.example"
BILL2 = raw_email(subject="Your December statement", message_id="<bill2@power.example>")
# Newest first: the second bill, Dana, Sam, the first bill (the newsletter is code's), then the
# spam folder's phishing and Sam.
ANSWERS = ["receipts_bills", "cold_outreach", "personal", "receipts_bills", "spam", "personal"]


def world_with_two_bills(tmp_path: Path, answers: list[str] = ANSWERS) -> World:
    world = make_world(tmp_path, answers)
    world.imap.add("INBOX", BILL2, sender=POWER)
    return world


def item(world: World, run_id: str, subject: str) -> ReviewItem:
    return next(i for i in review_items(world.brain, run_id) if i.subject == subject)


def correct_bills(world: World, run_id: str, *labels: str) -> list[int]:
    created: list[int] = []
    subjects = ["Your December statement", "Your statement is ready"]
    with world.brain.run("corrections", dry_run=True) as run:
        for subject, label in zip(subjects, labels, strict=False):
            correct(
                world.brain, run, item(world, run_id, subject), triage_run_id=run_id, label=label
            )
            created += update_candidates(world.brain, run, POWER)
    return created


def rule(label: str, kind: str = "sender_label", lesson_id: int = 1) -> Lesson:
    return Lesson(
        id=lesson_id,
        statement="test",
        scope=f"sender:{POWER}",
        kind=LessonKind.RULE,
        rule={"type": kind, "label": label},
        status=LessonStatus.PROMOTED,
        produced_by="test",
        run_ids=("r",),
        fired_count=0,
        created_at="now",
        promoted_at="now",
        last_fired_at=None,
    )


# --- review and correct ----------------------------------------------------------------------


def test_review_numbers_the_runs_decisions_without_bodies(tmp_path: Path) -> None:
    world = world_with_two_bills(tmp_path)
    report = world.run()
    assert latest_triage_run(world.brain) == report.run_id
    items = review_items(world.brain, report.run_id)
    assert [i.number for i in items] == list(range(1, 8))
    first = items[0]
    assert (first.sender, first.subject, first.label) == (
        POWER,
        "Your December statement",
        "receipts_bills",
    )
    assert first.planned_folder == "Hugo/Receipts"
    assert all("Amount due" not in i.subject for i in items)


def test_a_correction_is_logged_by_the_owner_with_an_episode(tmp_path: Path) -> None:
    world = world_with_two_bills(tmp_path)
    run_id = world.run().run_id
    with world.brain.run("corrections", dry_run=True) as run:
        found = correct(
            world.brain,
            run,
            item(world, run_id, "Your statement is ready"),
            triage_run_id=run_id,
            label="important",
            topic="orders",
        )
    (log,) = world.brain.conn.execute(
        "SELECT actor, data FROM raw_log WHERE kind = 'correction'"
    ).fetchall()
    assert log["actor"] == "owner"
    assert json.loads(log["data"])["label"] == "important"
    assert POWER not in log["data"]
    (episode,) = [e for e in world.brain.episodes() if e.kind == "correction"]
    assert episode.scopes == (f"sender:{POWER}",)
    assert "receipts_bills -> important (orders)" in episode.summary
    assert found.triage_run_id == run_id


def test_bad_labels_topics_and_agreeing_corrections_are_refused(tmp_path: Path) -> None:
    world = world_with_two_bills(tmp_path)
    run_id = world.run().run_id
    bill = item(world, run_id, "Your statement is ready")
    with world.brain.run("corrections", dry_run=True) as run:
        with pytest.raises(CorrectionError, match="not a label"):
            correct(world.brain, run, bill, triage_run_id=run_id, label="urgent")
        with pytest.raises(CorrectionError, match="not a topic"):
            correct(world.brain, run, bill, triage_run_id=run_id, label="important", topic="x")
        with pytest.raises(CorrectionError, match="only an important email has a topic"):
            correct(world.brain, run, bill, triage_run_id=run_id, label="promo", topic="work")
        with pytest.raises(CorrectionError, match="already said receipts_bills"):
            correct(world.brain, run, bill, triage_run_id=run_id, label="receipts_bills")
        correct(world.brain, run, bill, triage_run_id=run_id, label="promo")
        with pytest.raises(CorrectionError, match="already recorded"):
            correct(world.brain, run, bill, triage_run_id=run_id, label="promo")


def test_a_batch_reads_numbers_labels_and_topics() -> None:
    assert parse_batch(["3", "important", "orders,", "7", "promo"]) == [
        (3, "important", "orders"),
        (7, "promo", None),
    ]
    with pytest.raises(CorrectionError, match="no label"):
        parse_batch(["3"])
    with pytest.raises(CorrectionError, match="email number"):
        parse_batch(["promo", "3"])


# --- candidate lessons -----------------------------------------------------------------------


def test_one_correction_makes_no_lesson_and_two_do(tmp_path: Path) -> None:
    world = world_with_two_bills(tmp_path)
    run_id = world.run().run_id
    assert correct_bills(world, run_id, "promo") == []
    assert world.brain.lessons() == []
    (lesson_id,) = correct_bills_second(world, run_id, "promo")
    (lesson,) = world.brain.lessons()
    assert lesson.id == lesson_id
    assert lesson.status is LessonStatus.CANDIDATE
    assert lesson.scope == f"sender:{POWER}"
    assert lesson.rule == {"type": "sender_label", "label": "promo"}
    found = provenance(world.brain, lesson_id)
    assert found.corrections == tuple(c.id for c in corrections(world.brain))
    assert run_id in found.runs
    assert set(found.message_ids) == {"<bill@power.example>", "<bill2@power.example>"}


def correct_bills_second(world: World, run_id: str, label: str) -> list[int]:
    with world.brain.run("corrections", dry_run=True) as run:
        correct(
            world.brain,
            run,
            item(world, run_id, "Your statement is ready"),
            triage_run_id=run_id,
            label=label,
        )
        return update_candidates(world.brain, run, POWER)


def test_contradictory_corrections_cancel_and_retire_the_candidate(tmp_path: Path) -> None:
    world = world_with_two_bills(tmp_path)
    run_id = world.run().run_id
    correct_bills(world, run_id, "promo", "promo")
    (candidate,) = world.brain.lessons(statuses=[LessonStatus.CANDIDATE])
    # The owner changes their mind about the first bill: the corrections now disagree.
    with world.brain.run("corrections", dry_run=True) as run:
        correct(
            world.brain,
            run,
            item(world, run_id, "Your December statement"),
            triage_run_id=run_id,
            label="important",
        )
        assert update_candidates(world.brain, run, POWER) == []
    (retired,) = world.brain.lessons(statuses=[LessonStatus.RETIRED])
    assert retired.id == candidate.id
    (cancelled,) = contradictions(world.brain)
    assert cancelled.sender == POWER
    assert cancelled.verdicts == {"important": 1, "promo": 1}
    assert "cancel" in render(world.brain)


# --- rules -----------------------------------------------------------------------------------


def test_a_rule_never_downgrades_important_or_personal() -> None:
    for protected in ("important", "personal"):
        outcome = apply_rule(rule("promo"), current=protected, in_spam=False, authenticated=True)
        assert outcome.label is None
        assert f"the model called it {protected}" in outcome.reason
    owner_said = apply_rule(
        rule("promo"),
        current="newsletter",
        in_spam=False,
        authenticated=True,
        owner_label="personal",
    )
    assert owner_said.label is None
    assert (
        apply_rule(rule("promo"), current="newsletter", in_spam=False, authenticated=None).label
        == "promo"
    )


def test_an_unauthenticated_email_is_not_let_out_of_spam_by_a_rule() -> None:
    for authenticated in (False, None):
        rescued = apply_rule(
            rule("important"), current=None, in_spam=True, authenticated=authenticated
        )
        assert rescued.label is None
        assert "not authenticated" in rescued.reason
        out_of_review = apply_rule(
            rule("promo"), current="spam", in_spam=False, authenticated=authenticated
        )
        assert out_of_review.label is None
        not_spam = apply_rule(
            rule("spam", "sender_not_label"),
            current="spam",
            in_spam=False,
            authenticated=authenticated,
        )
        assert not_spam.label is None
    assert (
        apply_rule(rule("important"), current=None, in_spam=True, authenticated=True).label
        == "important"
    )
    # Making mail spam needs no authentication: it hides nothing behind a forged address.
    assert (
        apply_rule(rule("spam"), current="promo", in_spam=False, authenticated=False).label
        == "spam"
    )


def test_a_spam_rule_waits_for_the_model_and_only_after_it(tmp_path: Path) -> None:
    outcome = apply_rule(rule("spam"), current=None, in_spam=False, authenticated=True)
    assert outcome.label is None
    assert "after the model" in outcome.reason


def test_authentication_comes_only_from_yahoos_own_header_for_the_senders_domain() -> None:
    def authenticated(results: list[str], sender: str = "Shop <orders@shop.example>") -> bool:
        message = raw_email(sender=sender)
        text = message.decode()
        headers = "".join(f"Authentication-Results: {r}\n" for r in results)
        return parse_message((headers + text).encode()).authenticated

    good = "mta.yahoo.com; dkim=pass header.i=@shop.example; spf=fail smtp.mailfrom=x.example"
    assert authenticated([good])
    assert authenticated(["mta.yahoo.com; spf=pass smtp.mailfrom=mail.shop.example"])
    assert not authenticated(["mta.yahoo.com; spf=pass smtp.mailfrom=evil.example"])
    assert not authenticated(["mta.yahoo.com; dkim=fail header.d=shop.example"])
    # A header the sender wrote, from any other server, or below Yahoo's, is not trusted.
    assert not authenticated(["evil.example; spf=pass smtp.mailfrom=shop.example"])
    assert not authenticated(
        ["mta.yahoo.com; spf=fail smtp.mailfrom=shop.example", good],
    )
    assert not authenticated([])


# --- detected corrections --------------------------------------------------------------------


def test_moves_out_of_and_into_spam_are_detected_read_only(tmp_path: Path) -> None:
    world = world_with_two_bills(tmp_path)
    world.run()
    inbox_bill = next(m for m in world.imap.folders["INBOX"] if b"bill2@" in m.raw)
    spam_sam = next(m for m in world.imap.folders["Bulk"] if b"sam2@" in m.raw)
    world.imap.owner_moves("INBOX", inbox_bill.uid, "Bulk")
    world.imap.owner_moves("Bulk", spam_sam.uid, "INBOX")
    world.imap.commands.clear()
    with world.brain.run("corrections", dry_run=True) as run:
        report = scan_corrections(world.brain, run, world.mail)
    assert world.imap.changes() == []
    assert report.moved == 2
    found = {c.message_id: c for c in report.recorded}
    assert found["<bill2@power.example>"].label == "spam"
    # Sam's photos were labelled personal and planned for a rescue: the move agrees with Hugo.
    assert "<sam2@mail.example>" not in found
    assert report.not_corrections == 1
    assert {c.source for c in corrections(world.brain)} == {"detected"}
    # A second scan records nothing twice.
    with world.brain.run("corrections", dry_run=True) as run:
        again = scan_corrections(world.brain, run, world.mail)
    assert again.recorded == []
    assert again.already_recorded == 1


def test_a_move_out_of_spam_that_hugo_left_there_is_a_not_spam_correction(tmp_path: Path) -> None:
    world = make_world(
        tmp_path, ["cold_outreach", "personal", "receipts_bills", "spam", "personal"]
    )
    world.run()
    phish = next(m for m in world.imap.folders["Bulk"] if b"phish@" in m.raw)
    world.imap.owner_moves("Bulk", phish.uid, "INBOX")
    with world.brain.run("corrections", dry_run=True) as run:
        report = scan_corrections(world.brain, run, world.mail)
    (found,) = report.recorded
    assert (found.label, found.not_label, found.hugo_label) == (None, "spam", "spam")


def test_a_changed_uidvalidity_or_a_deleted_email_is_skipped(tmp_path: Path) -> None:
    world = world_with_two_bills(tmp_path)
    world.run()
    world.imap.folders["Bulk"].clear()  # deleted by the owner: found nowhere
    with world.brain.run("corrections", dry_run=True) as run:
        report = scan_corrections(world.brain, run, world.mail)
    assert report.recorded == []
    assert sum(report.skipped.values()) == 2
    world.imap.uidvalidity = 1818
    with world.brain.run("corrections", dry_run=True) as run:
        changed = scan_corrections(world.brain, run, world.mail)
    assert changed.recorded == []
    assert changed.still_there == 0
    assert any("UIDVALIDITY" in why for why in changed.skipped)


def test_triage_scans_for_corrections_first(tmp_path: Path) -> None:
    # The second run: the inbox's Dana, Sam and bill, then the spam folder's bill, phishing, Sam.
    again = ["cold_outreach", "personal", "receipts_bills", "receipts_bills", "spam", "personal"]
    world = world_with_two_bills(tmp_path, ANSWERS + again)
    world.run()
    inbox_bill = next(m for m in world.imap.folders["INBOX"] if b"bill2@" in m.raw)
    world.imap.owner_moves("INBOX", inbox_bill.uid, "Bulk")
    report = world.run()
    assert report.corrections is not None
    assert len(report.corrections.recorded) == 1


# --- replay, promotion, pruning --------------------------------------------------------------


def test_replay_lists_changes_runs_the_dev_eval_and_gates_it(tmp_path: Path) -> None:
    world = world_with_two_bills(tmp_path)
    run_id = world.run().run_id
    correct_bills(world, run_id, "promo", "promo")
    (lesson,) = world.brain.lessons()
    changes = ledger_changes(world.brain, lesson)
    assert {(c.old, c.new, c.verdict) for c in changes} == {("receipts_bills", "promo", "fix")}
    assert len(changes) == 2

    eval_dir = tmp_path / "eval"
    write_eval_set(eval_dir, ROWS)
    eval_set = load_eval_set(eval_dir, "dev")
    world.ollama.answers = [json.dumps({"label": a}) for a in RIGHT + RIGHT]
    baseline = run_eval(world.brain, world.model, world.skill, eval_set, name="base", think=None)
    with_rule = run_eval(
        world.brain,
        world.model,
        world.skill,
        eval_set,
        name="replay",
        think=None,
        extra_rules=[lesson],
    )
    found = dev_changes(lesson, eval_set, baseline)
    assert [(c.old, c.new, c.owner, c.verdict) for c in found] == [
        ("receipts_bills", "promo", "receipts_bills", "wrong")
    ]
    assert with_rule["emails"][0]["label"] == "promo"
    assert with_rule["replayed_lessons"] == [lesson.id]
    result = gate(baseline, with_rule)
    assert not result.passed  # the dev bill is the owner's receipts_bills: the rule breaks it
    with world.brain.run("lesson-replay", dry_run=True) as run:
        record_replay(
            world.brain,
            run,
            lesson,
            skill=world.skill.name,
            skill_version=world.skill.version,
            eval_run=with_rule["id"],
            result=result,
            changes=[*changes, *found],
        )
    with (
        world.brain.run("lessons", dry_run=True) as run,
        pytest.raises(BrainError, match="no replay"),
    ):
        promote(
            world.brain, run, lesson.id, skill=world.skill.name, skill_version=world.skill.version
        )
    # The eval never counts firings.
    assert world.brain.lessons()[0].fired_count == 0
    with pytest.raises(ValueError, match="dev set only"):
        dev_changes(lesson, eval_set.__class__(**{**eval_set.__dict__, "name": "test"}), baseline)


def test_promotion_needs_a_passing_replay_for_this_skill_version(tmp_path: Path) -> None:
    world = world_with_two_bills(tmp_path)
    run_id = world.run().run_id
    correct_bills(world, run_id, "promo", "promo")
    (lesson,) = world.brain.lessons()
    skill, version = world.skill.name, world.skill.version
    with world.brain.run("lessons", dry_run=True) as run:
        with pytest.raises(BrainError, match="no replay that passed"):
            promote(world.brain, run, lesson.id, skill=skill, skill_version=version)
        world.brain.conn.execute(
            "INSERT INTO lesson_replays (lesson_id, at, run_id, skill, skill_version, eval_run, "
            "baseline_run, gate_passed, changed, uncorrected) "
            "VALUES (?, 'now', ?, ?, ?, 'e', 'b', 1, 2, 0)",
            (lesson.id, run.id, skill, version - 1),
        )
        with pytest.raises(BrainError, match="no replay that passed"):
            promote(world.brain, run, lesson.id, skill=skill, skill_version=version)
        world.brain.conn.execute(
            "UPDATE lesson_replays SET skill_version = ? WHERE lesson_id = ?", (version, lesson.id)
        )
        promote(world.brain, run, lesson.id, skill=skill, skill_version=version)
    (promoted,) = world.brain.lessons(statuses=[LessonStatus.PROMOTED])
    assert promoted.id == lesson.id
    assert prunable(world.brain) == [promoted]
    with (
        world.brain.run("lessons", dry_run=True) as run,
        pytest.raises(BrainError, match="only candidates"),
    ):
        world.brain.retire_lesson(run, lesson.id, actor=Actor.CODE)


def test_a_promoted_rule_fires_in_triage_and_is_no_longer_prunable(tmp_path: Path) -> None:
    world = world_with_two_bills(tmp_path, ANSWERS + ANSWERS)
    run_id = world.run().run_id
    correct_bills(world, run_id, "promo", "promo")
    (lesson,) = world.brain.lessons()
    with world.brain.run("lessons", dry_run=True) as run:
        world.brain.conn.execute(
            "INSERT INTO lesson_replays (lesson_id, at, run_id, skill, skill_version, eval_run, "
            "baseline_run, gate_passed, changed, uncorrected) "
            "VALUES (?, 'now', ?, ?, ?, 'e', 'b', 1, 2, 0)",
            (lesson.id, run.id, world.skill.name, world.skill.version),
        )
        promote(
            world.brain, run, lesson.id, skill=world.skill.name, skill_version=world.skill.version
        )
    report = world.run()
    bills = [e for e in report.emails if e.sender == POWER]
    assert {(e.label, e.decided_by, e.planned_folder) for e in bills} == {
        ("promo", "code", "Hugo/Promo")
    }
    (fired,) = world.brain.lessons(statuses=[LessonStatus.PROMOTED])
    assert fired.fired_count == 2
    assert prunable(world.brain) == []
    text = render(world.brain)
    assert "## Corrections by" in text
    assert "code rule: this sender is promo" in text


# --- the never-spam allowlist ------------------------------------------------------------------

SHOP = "deals@shop.example"
SHOP_AUTH = {
    "Authentication-Results": "mta.yahoo.com; spf=pass smtp.mailfrom=bounce.shop.example; "
    "dkim=pass header.d=shop.example"
}


def shop_mail(n: int, *, authenticated: bool = True) -> bytes:
    return raw_email(
        sender=f"Shop <{SHOP}>",
        subject=f"Shop update {n}",
        message_id=f"<shop{n}@shop.example>",
        headers=SHOP_AUTH if authenticated else None,
    )


def world_with_shop_in_spam(tmp_path: Path, shop_answers: list[str], **kwargs: bool) -> World:
    """The usual world plus two shop emails in the spam folder, read newest first."""
    answers = ["cold_outreach", "personal", "receipts_bills", *shop_answers, "spam", "personal"]
    world = make_world(tmp_path, answers)
    for n in (1, 2):
        world.imap.add("Bulk", shop_mail(n, **kwargs), sender=SHOP)
    return world


def never_spam_lessons(world: World) -> list[Lesson]:
    return [
        lesson
        for lesson in world.brain.lessons()
        if (lesson.rule or {}).get("type") == "sender_never_spam"
    ]


def test_one_rescue_makes_no_allowlist_lesson_and_two_do(tmp_path: Path) -> None:
    world = world_with_shop_in_spam(tmp_path, ["spam", "spam"])
    world.run()
    shop = [m for m in world.imap.folders["Bulk"] if b"shop.example" in m.raw]
    world.imap.owner_moves("Bulk", shop[0].uid, "INBOX")
    with world.brain.run("corrections", dry_run=True) as run:
        first = scan_corrections(world.brain, run, world.mail)
    assert [c.not_label for c in first.recorded] == ["spam"]
    assert never_spam_lessons(world) == []
    world.imap.owner_moves("Bulk", shop[1].uid, "INBOX")
    with world.brain.run("corrections", dry_run=True) as run:
        second = scan_corrections(world.brain, run, world.mail)
    (lesson,) = never_spam_lessons(world)
    assert second.lessons == [lesson.id]
    assert (lesson.status, lesson.scope) == (LessonStatus.CANDIDATE, f"sender:{SHOP}")
    assert len(provenance(world.brain, lesson.id).corrections) == 2
    # Nothing in the shop's world says spam, so a spam correction would cancel it.
    assert contradictions(world.brain) == []


def test_owner_labels_on_spam_folder_mail_count_as_rescues(tmp_path: Path) -> None:
    world = world_with_shop_in_spam(tmp_path, ["spam", "spam"])
    run_id = world.run().run_id
    with world.brain.run("corrections", dry_run=True) as run:
        for n in (1, 2):
            correct(
                world.brain,
                run,
                item(world, run_id, f"Shop update {n}"),
                triage_run_id=run_id,
                label="promo",
            )
            update_candidates(world.brain, run, SHOP)
    (lesson,) = never_spam_lessons(world)
    assert lesson.status is LessonStatus.CANDIDATE


def test_a_rescue_and_a_spam_correction_cancel_the_allowlist(tmp_path: Path) -> None:
    world = world_with_shop_in_spam(tmp_path, ["spam", "spam"])
    world.imap.add("INBOX", shop_mail(3), sender=SHOP)
    world.ollama.answers.insert(0, json.dumps({"label": "promo"}))
    run_id = world.run().run_id
    with world.brain.run("corrections", dry_run=True) as run:
        for n, label in ((1, "promo"), (2, "newsletter")):
            correct(
                world.brain,
                run,
                item(world, run_id, f"Shop update {n}"),
                triage_run_id=run_id,
                label=label,
            )
        update_candidates(world.brain, run, SHOP)
    (lesson,) = never_spam_lessons(world)
    assert lesson.status is LessonStatus.CANDIDATE
    # The owner then says the shop's inbox email is spam: the allowlist cancels.
    with world.brain.run("corrections", dry_run=True) as run:
        correct(
            world.brain,
            run,
            item(world, run_id, "Shop update 3"),
            triage_run_id=run_id,
            label="spam",
        )
        update_candidates(world.brain, run, SHOP)
    (lesson,) = never_spam_lessons(world)
    assert lesson.status is LessonStatus.RETIRED
    assert any(c.kind == "never_spam" for c in contradictions(world.brain))


def promoted_allowlist(world: World) -> Lesson:
    with world.brain.run("cli", dry_run=False) as run:
        lesson = world.brain.add_candidate_lesson(
            run,
            f"Mail from {SHOP} is never spam.",
            scope=f"sender:{SHOP}",
            produced_by="test",
            run_ids=[run.id],
            rule={"type": "sender_never_spam"},
        )
        world.brain.promote_lesson(run, lesson, approved_by=Actor.OWNER)
    (promoted,) = world.brain.lessons(statuses=[LessonStatus.PROMOTED])
    return promoted


def shop_decisions(report: object) -> dict[str, tuple[str | None, str, str | None]]:
    return {
        e.subject: (e.label, e.status, e.planned_folder)
        for e in report.emails  # type: ignore[attr-defined]
        if e.sender == SHOP
    }


def test_an_allowlisted_sender_is_rescued_and_model_says_spam_goes_to_the_owner(
    tmp_path: Path,
) -> None:
    # Newest first: shop 2 the model calls spam, shop 1 promo.
    world = world_with_shop_in_spam(tmp_path, ["spam", "promo"])
    promoted_allowlist(world)
    report = world.run()
    assert shop_decisions(report) == {
        "Shop update 1": ("promo", "labelled", "Hugo/Rescued"),
        "Shop update 2": (None, "needs_owner", None),
    }
    (fired,) = world.brain.lessons(statuses=[LessonStatus.PROMOTED])
    assert fired.fired_count == 2
    # Nothing was moved: the run was a dry run, and nothing ever goes to spam.
    assert world.imap.changes() == []
    assert "code rule: this sender is never spam" in render(world.brain)


def test_an_unauthenticated_sender_is_not_rescued_by_the_allowlist(tmp_path: Path) -> None:
    world = world_with_shop_in_spam(tmp_path, ["spam", "promo"], authenticated=False)
    promoted_allowlist(world)
    report = world.run()
    # Both stay in the spam folder, labelled as without the rule: the stranger's promo is still
    # overruled to spam, and the model's spam is not handed to the owner either.
    assert shop_decisions(report) == {
        "Shop update 1": ("spam", "labelled", None),
        "Shop update 2": ("spam", "labelled", None),
    }
    (unfired,) = world.brain.lessons(statuses=[LessonStatus.PROMOTED])
    assert unfired.fired_count == 0


def test_the_allowlist_never_sends_mail_to_spam_or_touches_the_inbox(tmp_path: Path) -> None:
    world = world_with_shop_in_spam(tmp_path, ["spam", "spam"])
    world.imap.add("INBOX", shop_mail(3), sender=SHOP)
    world.ollama.answers.insert(0, json.dumps({"label": "promo"}))
    promoted_allowlist(world)
    decided = shop_decisions(world.run())
    assert decided["Shop update 3"] == ("promo", "labelled", "Hugo/Promo")
    assert all(
        status == "needs_owner" for _, status, _ in (decided[f"Shop update {n}"] for n in (1, 2))
    )


def test_replay_lists_the_spam_folder_mail_the_allowlist_would_rescue(tmp_path: Path) -> None:
    world = world_with_shop_in_spam(tmp_path, ["spam", "promo"])
    world.run()
    lesson = promoted_allowlist(world)
    # Without the rule, a stranger's promo in the spam folder was overruled to spam: the
    # replay still sees the model's own answer, as triage would.
    changes = {c.ref: c for c in ledger_changes(world.brain, lesson)}
    assert sorted((c.old, c.new, c.action) for c in changes.values()) == [
        ("spam", "needs_owner", "hand to the owner (model said spam)"),
        ("spam", "promo", "rescue to Hugo/Rescued"),
    ]
    eval_dir = tmp_path / "eval"
    write_eval_set(eval_dir, ROWS)
    eval_set = load_eval_set(eval_dir, "dev")
    assert dev_changes(lesson, eval_set, {"emails": []}) == []
