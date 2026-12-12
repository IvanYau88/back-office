"""The yahoo-triage run: read, label, plan where each email goes, and move only when live.

    LIST folders --> for the inbox and the spam folder: open read-only, fetch the newest
    --> sender history (cached, else looked up with IMAP searches)
    --> for each email: code settles it, or the model decides and code checks the answer
    --> plan its folder --> in a live run only: move it into Hugo/<folder>

Where a label sends an email:

| Found in    | Label                                  | Goes to                     |
|-------------|----------------------------------------|-----------------------------|
| inbox       | important, personal, unsure, needs Zoe | stays in the inbox          |
| inbox       | receipts_bills                         | Hugo/Receipts               |
| inbox       | newsletter                             | Hugo/Newsletters            |
| inbox       | promo                                  | Hugo/Promo                  |
| inbox       | cold_outreach                          | Hugo/Cold                   |
| inbox       | spam                                   | Hugo/Review, never deleted  |
| spam folder | spam, unsure, needs Zoe                | stays where it is           |
| spam folder | any other label                        | Hugo/Rescued                |

A dry run opens folders read-only and moves nothing. A live run needs `allow_moves = true`
in `hugo.toml`, `--live` on the command line, and a server that offers MOVE.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta

from hugo.brain.mailstate import (
    MessageRecord,
    SenderHistory,
    record_message,
    save_sender_history,
    sender_history,
)
from hugo.brain.retrieval import recall
from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.mail.imap import Folder, Mailboxes, MailClient
from hugo.mail.message import MailMessage, parse_message
from hugo.model.client import DecisionStatus, ModelClient
from hugo.skills.loader import Skill
from hugo.triage.signals import UNSURE, Signals, label_checks, model_input, settle, signals_for

SKILL_NAME = "yahoo-triage"

INBOX_DESTINATIONS = {
    "receipts_bills": "Hugo/Receipts",
    "newsletter": "Hugo/Newsletters",
    "promo": "Hugo/Promo",
    "cold_outreach": "Hugo/Cold",
    "spam": "Hugo/Review",
}
RESCUED = "Hugo/Rescued"


@dataclass(frozen=True)
class TriagedEmail:
    item_ref: str
    folder: str
    in_spam: bool
    uid: int
    sender: str
    subject: str
    label: str | None
    status: str  # labelled, needs_zoe, or model_error
    decided_by: str  # code, model, or none
    reason: str
    planned_folder: str | None
    moved: bool
    seconds: float


@dataclass
class TriageReport:
    run_id: str = ""
    live: bool = False
    mailboxes: Mailboxes | None = None
    emails: list[TriagedEmail] = field(default_factory=list)

    @property
    def counts(self) -> Counter[str]:
        return Counter(email.label or email.status for email in self.emails)

    def summary(self) -> str:
        labelled = sum(1 for e in self.emails if e.status == "labelled")
        needs = sum(1 for e in self.emails if e.status == "needs_zoe")
        errors = sum(1 for e in self.emails if e.status == "model_error")
        planned = sum(1 for e in self.emails if e.planned_folder)
        moved = sum(1 for e in self.emails if e.moved)
        mode = "Triage" if self.live else "Triage dry run"
        moves = f"{moved} moved" if self.live else f"{planned} would move"
        line = f"{mode}: {labelled} labelled, {moves}, {needs} need Zoe"
        return line + (f", {errors} model errors" if errors else "")


def destination(label: str | None, *, in_spam: bool) -> str | None:
    """Where an email with `label` goes, or None to leave it where it is."""
    if label is None or label == UNSURE:
        return None
    if in_spam:
        return None if label == "spam" else RESCUED
    return INBOX_DESTINATIONS.get(label)


def run_triage(
    brain: Brain,
    model: ModelClient,
    mail: MailClient,
    skill: Skill,
    *,
    inbox_limit: int,
    spam_limit: int,
    history_days: int,
    live: bool,
) -> TriageReport:
    if skill.name != SKILL_NAME:
        raise ValueError(f"run_triage needs the {SKILL_NAME} skill")
    if live and not mail.live:
        raise ValueError("a live run needs a mail client opened for a live run")
    report = TriageReport(live=live)
    with brain.run(SKILL_NAME, dry_run=not live) as run:
        report.run_id = run.id
        model.verify_local()
        boxes = mail.mailboxes()
        report.mailboxes = boxes
        batches = [(boxes.inbox, inbox_limit, False)]
        if boxes.junk is not None and spam_limit > 0:
            batches.append((boxes.junk, spam_limit, True))
        fetched: list[tuple[Folder, bool, int, int, MailMessage]] = []
        for folder, limit, in_spam in batches:
            uidvalidity = mail.open(folder.name)
            for item in mail.fetch(mail.recent_uids(limit)):
                fetched.append((folder, in_spam, uidvalidity, item.uid, parse_message(item.raw)))
        histories = sender_histories(
            brain, mail, boxes, [m for *_, m in fetched], max_age=timedelta(days=history_days)
        )
        existing = mail.folders() if live else []
        for folder, in_spam, uidvalidity, uid, message in fetched:
            item_ref = f"yahoo:{folder.name}:{uidvalidity}:{uid}"
            signals = signals_for(message, histories.get(message.sender_address), in_spam=in_spam)
            email = _triage_one(
                brain,
                model,
                run,
                skill=skill,
                message=message,
                signals=signals,
                item_ref=item_ref,
                uid=uid,
            )
            if live and email.planned_folder is not None:
                email = _move(mail, brain, run, folder=folder, email=email, existing=existing)
            report.emails.append(email)
            record_message(
                brain,
                run,
                MessageRecord(
                    folder=folder.name,
                    uidvalidity=uidvalidity,
                    uid=uid,
                    message_id=message.message_id,
                    in_reply_to=message.in_reply_to,
                    sender=message.sender_address,
                    sent_at=message.date,
                    label=email.label,
                    status=email.status,
                    decided_by=email.decided_by,
                    planned_folder=email.planned_folder,
                    moved_to=email.planned_folder if email.moved else None,
                ),
            )
        brain.add_episode(run, "triage", report.summary())
    return report


def _triage_one(
    brain: Brain,
    model: ModelClient,
    run: Run,
    *,
    skill: Skill,
    message: MailMessage,
    signals: Signals,
    item_ref: str,
    uid: int,
) -> TriagedEmail:
    memory = recall(brain, skill, sender=message.sender_address or None)
    settled = settle(signals, memory)
    if settled is not None:
        if settled.lessons:
            brain.record_fired(run, list(settled.lessons), item_ref=item_ref)
        brain.log(
            run,
            LogKind.DECISION,
            Actor.CODE,
            item_ref=item_ref,
            data={"label": settled.label, "settled_by": settled.reason},
        )
        label: str | None = settled.label
        status, decided_by, reason, seconds = "labelled", "code", settled.reason, 0.0
    else:
        decision = model.decide(
            run,
            skill,
            model_input(message, signals),
            recall=memory,
            checks=label_checks(signals),
            item_ref=item_ref,
        )
        seconds = decision.wall_ms / 1000
        if decision.status is DecisionStatus.OK and decision.output is not None:
            label = str(decision.output["label"])
            status, decided_by = "labelled", "model"
            reason = f"model, {decision.failed_checks} failed check(s) before passing"
        elif decision.status is DecisionStatus.NEEDS_ZOE:
            label, status, decided_by = None, "needs_zoe", "none"
            reason = "the answer failed its checks after every retry"
        else:
            label, status, decided_by, reason = None, "model_error", "none", decision.reason
    planned = destination(label, in_spam=signals.in_spam_folder) if status == "labelled" else None
    brain.log(
        run,
        LogKind.ACTION,
        Actor.CODE,
        item_ref=item_ref,
        data={"planned_folder": planned, "moved": False, "dry_run": run.dry_run},
    )
    return TriagedEmail(
        item_ref=item_ref,
        folder=item_ref.split(":")[1],
        in_spam=signals.in_spam_folder,
        uid=uid,
        sender=message.sender_address,
        subject=message.subject,
        label=label,
        status=status,
        decided_by=decided_by,
        reason=reason,
        planned_folder=planned,
        moved=False,
        seconds=seconds,
    )


def _move(
    mail: MailClient,
    brain: Brain,
    run: Run,
    *,
    folder: Folder,
    email: TriagedEmail,
    existing: list[Folder],
) -> TriagedEmail:
    target = email.planned_folder
    assert target is not None
    mail.ensure_folder("Hugo", existing)
    mail.ensure_folder(target, existing)
    existing.extend([Folder("Hugo", ()), Folder(target, ())])
    mail.open(folder.name)
    mail.move(email.uid, target)
    brain.log(
        run,
        LogKind.OUTCOME,
        Actor.CODE,
        item_ref=email.item_ref,
        data={"moved_to": target},
    )
    return TriagedEmail(**{**email.__dict__, "moved": True})


def sender_histories(
    brain: Brain,
    mail: MailClient,
    boxes: Mailboxes,
    messages: list[MailMessage],
    *,
    max_age: timedelta,
) -> dict[str, SenderHistory]:
    """Each sender's history, from the cache or looked up once per sender this run."""
    found: dict[str, SenderHistory] = {}
    for address in dict.fromkeys(m.sender_address for m in messages if m.sender_address):
        cached = sender_history(brain, address, max_age=max_age)
        if cached is not None:
            found[address] = cached
            continue
        wrote = (
            mail.count_matching(boxes.sent.name, "TO", address) if boxes.sent is not None else None
        )
        received = mail.count_matching(boxes.inbox.name, "FROM", address)
        found[address] = save_sender_history(brain, address, zoe_wrote_to=wrote, received=received)
    return found
