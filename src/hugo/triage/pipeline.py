"""The yahoo-triage run: read, label, plan where each email goes, and move only when live.

    LIST folders --> for the inbox and the spam folder: open read-only, fetch the newest
    --> sender history (cached, else looked up in batches: Sent once for every TO search,
        then the inbox and Archive once each for every FROM search)
    --> for each email: code settles it, or the model decides and code checks the answer
    --> plan its folder --> in a live run only: move it into Hugo/<folder>

Where a label sends an email:

| Found in    | Label                                    | Goes to                    |
|-------------|------------------------------------------|----------------------------|
| inbox       | important, personal, unsure, needs owner | stays in the inbox         |
| inbox       | receipts_bills                           | Hugo/Receipts              |
| inbox       | newsletter                               | Hugo/Newsletters           |
| inbox       | notification                             | Hugo/Notifications         |
| inbox       | social                                   | Hugo/Social                |
| inbox       | promo                                    | Hugo/Promo                 |
| inbox       | cold_outreach                            | Hugo/Cold                  |
| inbox       | spam                                     | Hugo/Review, never deleted |
| spam folder | important, personal, receipts_bills      | Hugo/Rescued               |
| spam folder | any other label, needs owner             | stays where it is          |

The pipeline never prints. A caller that wants to show progress passes `progress`, which is
called when a folder is read, when sender history is looked up, and as each email is decided.

A dry run opens folders read-only and moves nothing. A live run needs `allow_moves = true`
in `hugo.toml`, `--live` on the command line, and a server that offers MOVE.
"""

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from hugo.brain.mailstate import (
    ACCOUNT,
    MessageRecord,
    SenderHistory,
    excerpt,
    record_message,
    save_sender_history,
    sender_history,
)
from hugo.brain.retrieval import Recall, recall
from hugo.brain.store import OWNER_FALLBACK, Actor, Brain, Lesson, LogKind, Run
from hugo.learn.corrections import owner_label_for
from hugo.learn.detect import ScanReport, scan_corrections
from hugo.mail.imap import Folder, Mailboxes, MailClient
from hugo.mail.message import MailMessage, parse_message
from hugo.model.client import Decision, DecisionStatus, ModelClient
from hugo.secret import Secret
from hugo.skills.loader import Skill
from hugo.triage.rules import (
    NeverSpamOutcome,
    RuleOutcome,
    apply_never_spam,
    apply_rule,
    before_model,
    never_spam_rule,
    sender_rule,
)
from hugo.triage.signals import (
    RESCUE_LABELS,
    UNSURE,
    Settled,
    Signals,
    label_checks,
    model_input,
    settle,
    signals_for,
)

SKILL_NAME = "yahoo-triage"

INBOX_DESTINATIONS = {
    "receipts_bills": "Hugo/Receipts",
    "newsletter": "Hugo/Newsletters",
    "notification": "Hugo/Notifications",
    "social": "Hugo/Social",
    "promo": "Hugo/Promo",
    "cold_outreach": "Hugo/Cold",
    "spam": "Hugo/Review",
}
RESCUED = "Hugo/Rescued"
# Personal mail services. A business bills from its own domain, never from one of these.
FREE_MAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "msn.com",
        "yahoo.com",
        "ymail.com",
        "aol.com",
        "icloud.com",
        "me.com",
        "proton.me",
        "protonmail.com",
        "gmx.com",
        "mail.com",
    }
)


@dataclass(frozen=True)
class TriagedEmail:
    item_ref: str
    folder: str
    in_spam: bool
    uid: int
    sender: str
    subject: str
    label: str | None
    status: str  # labelled, needs_owner, or model_error
    decided_by: str  # code, model, or none
    reason: str
    planned_folder: str | None
    moved: bool
    seconds: float


@dataclass(frozen=True)
class ReadingFolder:
    folder: str
    in_spam: bool
    emails: int


@dataclass(frozen=True)
class LookingUpSenders:
    senders: int
    cached: int


Progress = ReadingFolder | LookingUpSenders | TriagedEmail


@dataclass
class TriageReport:
    run_id: str = ""
    live: bool = False
    owner: str = OWNER_FALLBACK  # how the summary names the owner
    mailboxes: Mailboxes | None = None
    emails: list[TriagedEmail] = field(default_factory=list)
    skipped: int = 0  # mail an earlier attempt of the same runtime event already decided
    corrections: ScanReport | None = None  # the owner's moves found before triage

    @property
    def counts(self) -> Counter[str]:
        return Counter(email.label or email.status for email in self.emails)

    def summary(self) -> str:
        labelled = sum(1 for e in self.emails if e.status == "labelled")
        needs = sum(1 for e in self.emails if e.status == "needs_owner")
        errors = sum(1 for e in self.emails if e.status == "model_error")
        planned = sum(1 for e in self.emails if e.planned_folder)
        moved = sum(1 for e in self.emails if e.moved)
        mode = "Triage" if self.live else "Triage dry run"
        moves = f"{moved} moved" if self.live else f"{planned} would move"
        line = f"{mode}: {labelled} labelled, {moves}, {needs} need {self.owner}"
        return line + (f", {errors} model errors" if errors else "")


def destination(label: str | None, *, in_spam: bool) -> str | None:
    """Where an email with `label` goes, or None to leave it where it is."""
    if label is None or label == UNSURE:
        return None
    if in_spam:
        return RESCUED if label in RESCUE_LABELS else None
    return INBOX_DESTINATIONS.get(label)


@dataclass(frozen=True)
class NewMail:
    """Inbox mail that arrived after triage last looked: UIDs above `after_uid` and below
    `uidnext`, valid while the inbox keeps `uidvalidity`."""

    uidvalidity: int
    after_uid: int
    uidnext: int


@dataclass(frozen=True)
class TriagePlan:
    """What one triage run reads.

    `newest` reads the newest `inbox_limit` inbox and `spam_limit` spam-folder messages, as
    `hugo triage` does; `new_mail` adds inbox ranges found by polling, at most `inbox_limit`
    each. `already_done(folder, uidvalidity, uid)` is how a retried runtime event skips mail an
    earlier attempt already decided, so a retry never repeats work.
    """

    inbox_limit: int
    spam_limit: int
    newest: bool = True
    new_mail: tuple[NewMail, ...] = ()
    scan_corrections: bool = True
    already_done: Callable[[str, int, int], bool] | None = None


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
    progress: Callable[[Progress], None] | None = None,
) -> TriageReport:
    if skill.name != SKILL_NAME:
        raise ValueError(f"run_triage needs the {SKILL_NAME} skill")
    if live and not mail.live:
        raise ValueError("a live run needs a mail client opened for a live run")
    with brain.run(SKILL_NAME, dry_run=not live) as run:
        return triage_in_run(
            brain,
            run,
            model,
            mail,
            skill,
            plan=TriagePlan(inbox_limit=inbox_limit, spam_limit=spam_limit),
            history_days=history_days,
            progress=progress,
        )


def triage_in_run(
    brain: Brain,
    run: Run,
    model: ModelClient,
    mail: MailClient,
    skill: Skill,
    *,
    plan: TriagePlan,
    history_days: int,
    progress: Callable[[Progress], None] | None = None,
) -> TriageReport:
    """Triage what `plan` names inside `run`, which the caller opened and finishes. The run is
    live when it is not a dry run."""
    live = not run.dry_run
    if skill.name != SKILL_NAME or run.skill != SKILL_NAME:
        raise ValueError(f"triage needs the {SKILL_NAME} skill and a run of it")
    if live and not mail.live:
        raise ValueError("a live run needs a mail client opened for a live run")
    report = TriageReport(run_id=run.id, live=live, owner=brain.owner().label)
    model.verify_local(run)
    if plan.scan_corrections:
        report.corrections = scan_corrections(brain, run, mail)
    boxes = mail.mailboxes()
    report.mailboxes = boxes
    batches = [(boxes.inbox, plan.inbox_limit if plan.newest else 0, False)]
    if boxes.junk is not None and plan.newest and plan.spam_limit > 0:
        batches.append((boxes.junk, plan.spam_limit, True))
    fetched: list[tuple[Folder, bool, int, int, MailMessage]] = []
    for folder, limit, in_spam in batches:
        uidvalidity = mail.open(folder.name)
        uids = _uids_to_read(mail, plan, limit, uidvalidity, inbox=not in_spam)
        if plan.already_done is not None:
            done = plan.already_done
            report.skipped += sum(1 for uid in uids if done(folder.name, uidvalidity, uid))
            uids = [uid for uid in uids if not done(folder.name, uidvalidity, uid)]
        _tell(progress, ReadingFolder(folder.name, in_spam, len(uids)))
        for item in mail.fetch(uids):
            fetched.append((folder, in_spam, uidvalidity, item.uid, parse_message(item.raw)))
    histories = sender_histories(
        brain,
        mail,
        boxes,
        [m for *_, m in fetched],
        max_age=timedelta(days=history_days),
        progress=progress,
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
            email = _move(
                mail,
                brain,
                run,
                folder=folder,
                uidvalidity=uidvalidity,
                email=email,
                existing=existing,
            )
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
                subject=message.subject,
                authenticated=message.authenticated,
                in_spam=in_spam,
                sender_name=message.sender_name,
                excerpt=excerpt(message.snippet),
            ),
        )
        _tell(progress, email)
    brain.add_episode(run, "triage", report.summary())
    return report


def _uids_to_read(
    mail: MailClient, plan: TriagePlan, limit: int, uidvalidity: int, *, inbox: bool
) -> list[int]:
    """The open folder's UIDs that `plan` reads, newest first."""
    uids = set(mail.recent_uids(limit)) if limit > 0 else set()
    if inbox:
        for new in plan.new_mail:
            if new.uidvalidity == uidvalidity:
                uids.update(
                    mail.recent_uids(plan.inbox_limit, above=new.after_uid, below=new.uidnext)
                )
            else:  # the inbox was rebuilt: its old UIDs mean nothing, so read the newest
                uids.update(mail.recent_uids(plan.inbox_limit))
    return sorted(uids, reverse=True)


@dataclass(frozen=True)
class EmailDecision:
    """What Hugo decided for one email, by code or by the model, and where it would go."""

    label: str | None
    status: str  # labelled, needs_owner, or model_error
    decided_by: str  # code, model, or none
    reason: str
    planned_folder: str | None
    seconds: float
    recall: Recall | None
    settled_by_lessons: tuple[int, ...]  # rule lessons that settled or changed the label
    model_decision: Decision | None  # set when the model was asked
    rule_not_applied: str | None = None  # why a matching sender rule left the label alone


def decide_email(
    brain: Brain,
    model: ModelClient,
    run: Run,
    *,
    skill: Skill,
    sender: str,
    payload: Mapping[str, Any],
    signals: Signals,
    item_ref: str,
    think: bool | None = None,
    boundary_key: Secret | None = None,
    authenticated: bool | None = None,
    owner_label: str | None = None,
    extra_rules: Sequence[Lesson] = (),
) -> EmailDecision:
    """Decide one email the one way Hugo does, for `hugo triage` and the eval alike.

    The retrieval gate fetches memory, code settles the label if it can, and otherwise the
    model decides under the same checks, after which a learned sender rule may still change
    it (see `triage.rules`). Then code plans the folder. Nothing here moves mail, writes the
    message ledger, or counts lesson firings: callers do what their run needs.

    `authenticated` is whether SPF or DKIM passed for the sender's domain (None: unknown),
    `owner_label` a label the owner gave this email, and `extra_rules` rule lessons to apply
    as if promoted, for `hugo lesson replay`.
    """
    memory = recall(brain, skill, sender=sender or None)
    rule = sender_rule(sender, [*memory.rules, *extra_rules])
    allow = never_spam_rule(sender, [*memory.rules, *extra_rules])
    rescued = False
    rule_note = None
    settled = None
    if rule is not None and before_model(rule):
        outcome = apply_rule(
            rule,
            current=None,
            in_spam=signals.in_spam_folder,
            authenticated=authenticated,
            owner_label=owner_label,
        )
        settled = outcome.settled
        rule_note = None if settled is not None else outcome.reason
        rule = None  # used, either way
    settled = settled or settle(signals)
    model_decision: Decision | None = None
    fired: tuple[int, ...] = ()
    if settled is not None:
        fired = settled.lessons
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
        model_decision = model.decide(
            run,
            skill,
            payload,
            recall=memory,
            checks=label_checks(signals),
            item_ref=item_ref,
            think=think,
            boundary_key=boundary_key,
        )
        seconds = model_decision.wall_ms / 1000
        if model_decision.status is DecisionStatus.OK and model_decision.output is not None:
            draft = _Draft(
                label=str(model_decision.output["label"]),
                reason=f"model, {model_decision.failed_checks} failed check(s) before passing",
                fired=fired,
                note=rule_note,
            )
            _after_model(
                brain,
                run,
                item_ref,
                draft,
                rules=(rule, allow),
                signals=signals,
                sender=sender,
                authenticated=authenticated,
                owner_label=owner_label,
            )
            label, status, decided_by, reason = (
                draft.label,
                draft.status,
                draft.decided_by,
                draft.reason,
            )
            fired, rescued, rule_note = draft.fired, draft.rescued, draft.note
        elif model_decision.status is DecisionStatus.NEEDS_OWNER:
            label, status, decided_by = None, "needs_owner", "none"
            reason = "the answer failed its checks after every retry"
        else:
            label, status, decided_by = None, "model_error", "none"
            reason = model_decision.reason
    planned = destination(label, in_spam=signals.in_spam_folder) if status == "labelled" else None
    if rescued:
        planned = RESCUED
    brain.log(
        run,
        LogKind.ACTION,
        Actor.CODE,
        item_ref=item_ref,
        data={"planned_folder": planned, "moved": False, "dry_run": run.dry_run},
    )
    return EmailDecision(
        label=label,
        status=status,
        decided_by=decided_by,
        reason=reason,
        planned_folder=planned,
        seconds=seconds,
        recall=memory,
        settled_by_lessons=fired,
        model_decision=model_decision,
        rule_not_applied=rule_note,
    )


@dataclass
class _Draft:
    """A model answer on its way through code's checks and the sender's rules."""

    label: str | None
    reason: str
    fired: tuple[int, ...] = ()
    note: str | None = None
    status: str = "labelled"
    decided_by: str = "model"
    rescued: bool = False


def _after_model(
    brain: Brain,
    run: Run,
    item_ref: str,
    draft: _Draft,
    *,
    rules: tuple[Lesson | None, Lesson | None],
    signals: Signals,
    sender: str,
    authenticated: bool | None,
    owner_label: str | None,
) -> None:
    """Code's say after the model: overrule junk, then the sender's label rule, then its
    never-spam rule. Each step sees the label the one before it left, except that a never-spam
    rule that applies to the model's own answer stops the spam-folder overrule: the owner has
    rescued this sender, so it is no stranger."""
    rule, allow = rules
    label = str(draft.label)
    allowed = (
        allow is not None and _never_spam(allow, label, signals, authenticated, owner_label).fired
    )
    overruled = None if allowed else overrule(label, signals, sender)
    if overruled is not None:
        brain.log(
            run,
            LogKind.DECISION,
            Actor.CODE,
            item_ref=item_ref,
            data={"label": overruled.label, "model_label": label, "settled_by": "code"},
        )
        draft.label, draft.decided_by, draft.reason = overruled.label, "code", overruled.reason
    if rule is not None:
        outcome = apply_rule(
            rule,
            current=draft.label,
            in_spam=signals.in_spam_folder,
            authenticated=authenticated,
            owner_label=owner_label,
        )
        draft.note = _log_rule(brain, run, item_ref, outcome, model_label=str(draft.label))
        if outcome.settled is not None:
            draft.label, draft.decided_by, draft.reason = (
                outcome.settled.label,
                "code",
                outcome.reason,
            )
            draft.fired = outcome.settled.lessons
    if allow is not None:
        kept = _never_spam(allow, draft.label, signals, authenticated, owner_label)
        if not kept.fired:
            draft.note = draft.note or kept.reason
            return
        _log_never_spam(brain, run, item_ref, kept, label=draft.label)
        draft.fired = (*draft.fired, allow.id)
        draft.reason, draft.rescued = kept.reason, kept.rescue
        if kept.needs_owner:
            draft.label, draft.status, draft.decided_by = None, "needs_owner", "code"


def _log_rule(
    brain: Brain, run: Run, item_ref: str, outcome: RuleOutcome, *, model_label: str
) -> str | None:
    """Log a rule that changed the model's label; return why it did not, otherwise."""
    if outcome.settled is None:
        return outcome.reason
    brain.log(
        run,
        LogKind.DECISION,
        Actor.CODE,
        item_ref=item_ref,
        data={
            "label": outcome.settled.label,
            "model_label": model_label,
            "settled_by": outcome.reason,
        },
    )
    return None


def _never_spam(
    allow: Lesson,
    label: str | None,
    signals: Signals,
    authenticated: bool | None,
    owner_label: str | None,
) -> NeverSpamOutcome:
    return apply_never_spam(
        allow,
        current=label,
        in_spam=signals.in_spam_folder,
        authenticated=authenticated,
        owner_label=owner_label,
    )


def _log_never_spam(
    brain: Brain, run: Run, item_ref: str, kept: NeverSpamOutcome, *, label: str | None
) -> None:
    """Log a never-spam rule that rescued an email, or handed it to the owner."""
    if kept.needs_owner:
        brain.log(
            run,
            LogKind.NEEDS_OWNER,
            Actor.CODE,
            item_ref=item_ref,
            data={"model_label": label, "settled_by": kept.reason},
        )
        return
    brain.log(
        run,
        LogKind.DECISION,
        Actor.CODE,
        item_ref=item_ref,
        data={"label": label, "planned_folder": RESCUED, "settled_by": kept.reason},
    )


def overrule(label: str, signals: Signals, sender: str) -> Settled | None:
    """Spam, when facts code is sure of show the model's answer is junk. Otherwise None.

    Both rules need a sender the owner has never written to and never heard from before; an
    unknown history never counts as a stranger.

    - In the spam folder, any answer that would leave the email there is spam: the mail stays
      where it is either way, and the label now says why.
    - A receipt or bill from a personal mail address is a fake invoice: a business bills from
      its own domain.
    """
    if label == "spam" or signals.owner_wrote_to != 0 or signals.received_before != 0:
        return None
    if signals.in_spam_folder and label not in RESCUE_LABELS:
        return Settled("spam", f"a stranger's {label} answer in the spam folder is spam")
    domain = sender.rsplit("@", 1)[-1].lower() if "@" in sender else ""
    if label == "receipts_bills" and domain in FREE_MAIL_DOMAINS:
        return Settled("spam", "a receipt from a stranger's personal mail address is a fake")
    return None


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
    decided = decide_email(
        brain,
        model,
        run,
        skill=skill,
        sender=message.sender_address,
        payload=model_input(message, signals),
        signals=signals,
        item_ref=item_ref,
        authenticated=message.authenticated,
        owner_label=owner_label_for(brain, message.message_id),
    )
    if decided.settled_by_lessons:
        brain.record_fired(run, list(decided.settled_by_lessons), item_ref=item_ref)
    return TriagedEmail(
        item_ref=item_ref,
        folder=item_ref.split(":")[1],
        in_spam=signals.in_spam_folder,
        uid=uid,
        sender=message.sender_address,
        subject=message.subject,
        label=decided.label,
        status=decided.status,
        decided_by=decided.decided_by,
        reason=decided.reason,
        planned_folder=decided.planned_folder,
        moved=False,
        seconds=decided.seconds,
    )


def _move(
    mail: MailClient,
    brain: Brain,
    run: Run,
    *,
    folder: Folder,
    uidvalidity: int,
    email: TriagedEmail,
    existing: list[Folder],
) -> TriagedEmail:
    target = email.planned_folder
    assert target is not None
    # A retry never repeats a move: the ledger must not say it moved, and the email must still
    # be in the folder it was read from, under the same UIDVALIDITY.
    moved = brain.conn.execute(
        "SELECT moved_to FROM messages WHERE account = ? AND folder = ? AND uidvalidity = ? "
        "AND uid = ?",
        (ACCOUNT, folder.name, uidvalidity, email.uid),
    ).fetchone()
    still_there = mail.open(folder.name) == uidvalidity and email.uid in mail.recent_uids(None)
    if (moved is not None and moved["moved_to"] is not None) or not still_there:
        brain.log(
            run,
            LogKind.OUTCOME,
            Actor.CODE,
            item_ref=email.item_ref,
            data={"move_skipped": "already moved" if still_there else "no longer in the folder"},
        )
        return email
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
    progress: Callable[[Progress], None] | None = None,
) -> dict[str, SenderHistory]:
    """Each sender's history, from the cache or looked up for every uncached sender at once.

    Each folder is opened once for all the lookups, never once per sender. `received` counts
    mail from the sender in the inbox and the Archive folder. If any search for a sender fails,
    that part of its history is unknown (None), which counts as known contact.
    """
    addresses = list(dict.fromkeys(m.sender_address for m in messages if m.sender_address))
    found: dict[str, SenderHistory] = {}
    for address in addresses:
        cached = sender_history(brain, address, max_age=max_age)
        if cached is not None:
            found[address] = cached
    missing = [address for address in addresses if address not in found]
    _tell(progress, LookingUpSenders(senders=len(addresses), cached=len(found)))
    if not missing:
        return found
    unknown: dict[str, int | None] = dict.fromkeys(missing)
    wrote = mail.count_each(boxes.sent.name, "TO", missing) if boxes.sent else unknown
    inbox = mail.count_each(boxes.inbox.name, "FROM", missing)
    # No Archive folder means nothing was archived, so it adds nothing.
    archive = (
        mail.count_each(boxes.archive.name, "FROM", missing)
        if boxes.archive
        else dict.fromkeys(missing, 0)
    )
    for address in missing:
        in_inbox, in_archive = inbox[address], archive[address]
        received = None if in_inbox is None or in_archive is None else in_inbox + in_archive
        found[address] = save_sender_history(
            brain, address, owner_wrote_to=wrote[address], received=received
        )
    return found


def _tell(progress: Callable[[Progress], None] | None, event: Progress) -> None:
    if progress is not None:
        progress(event)
