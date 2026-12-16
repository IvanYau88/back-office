"""Job tracking for a batch of emails: code links what it can, the model decides the rest.

For each email, oldest first, that tracking has not decided before:

1. Code links it by thread (In-Reply-To and References name an email already linked), then by
   sender address, then by sender domain, when exactly one application has mail from there.
   Hiring platforms and free mail domains never link by domain.
2. Otherwise the model answers which application it belongs to (`job-match`). `new` asks the
   model for exact quotes of the company and role (`job-new`) and creates the application;
   `not_job_related` is recorded so the email is never asked about again.
3. A linked email gets one more decision: what stage it moves the application to
   (`job-stage`). The owner's edits win (`store.move_stage`).

A decision that fails its checks after the retries needs the owner and changes nothing. A
model error changes nothing and leaves the email for the next run.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.jobsearch import store
from hugo.jobsearch.decide import (
    MATCH_SKILL,
    NEW,
    NEW_SKILL,
    NO_CHANGE,
    NOT_JOB,
    STAGE_SKILL,
    JobMail,
    candidate_id,
    candidates,
    company_domain,
    fallback_company,
    match_input,
    match_skill,
    new_input,
    on_platform,
    quote_check,
    stage_input,
)
from hugo.model.client import Decision, DecisionStatus, ModelClient
from hugo.skills.loader import Skill


@dataclass(frozen=True)
class JobSkills:
    match: Skill
    stage: Skill
    new: Skill


def load_job_skills(load: Callable[[str], Skill]) -> JobSkills:
    return JobSkills(match=load(MATCH_SKILL), stage=load(STAGE_SKILL), new=load(NEW_SKILL))


@dataclass(frozen=True)
class Tracked:
    """What tracking did with one email."""

    ref: str
    message_id: str
    outcome: str  # linked, new, not_job_related, needs_owner, model_error, skipped
    application_id: int | None = None
    linked_by: str | None = None  # thread, sender, domain, model, new
    stage: str | None = None  # the stage it moved the application to, or no_change
    company_from: str | None = None  # quote or sender, for a new application
    quote_attempts: int = 0  # how many answers the job-new decision took
    quotes_failed: int = 0  # answers whose quotes code could not find in the email


@dataclass
class TrackReport:
    emails: list[Tracked] = field(default_factory=list)

    def count(self, outcome: str) -> int:
        return sum(1 for e in self.emails if e.outcome == outcome)

    @property
    def needs_owner(self) -> list[Tracked]:
        return [e for e in self.emails if e.outcome == "needs_owner"]

    def summary(self) -> str:
        return (
            f"Job tracking: {len(self.emails)} emails, {self.count('linked')} linked, "
            f"{self.count('new')} new applications, {self.count(NOT_JOB)} not job related, "
            f"{self.count('needs_owner')} need the owner, {self.count('model_error')} model errors"
        )


def track(
    brain: Brain,
    run: Run,
    model: ModelClient,
    skills: JobSkills,
    mails: Sequence[JobMail],
) -> TrackReport:
    report = TrackReport()
    for mail in sorted(mails, key=lambda m: (m.sent_at or "9999", m.ref)):
        report.emails.append(_track_one(brain, run, model, skills, mail))
    brain.add_episode(run, "jobs", report.summary())
    return report


def _track_one(
    brain: Brain, run: Run, model: ModelClient, skills: JobSkills, mail: JobMail
) -> Tracked:
    key = mail.key
    if store.mail_status(brain, key) is not None or store.link_of(brain, key) is not None:
        return Tracked(mail.ref, key, "skipped")
    found = _code_link(brain, mail)
    if found is not None:
        app_id, how = found
        store.link(
            brain,
            run,
            app_id,
            message_id=key,
            sender=mail.sender_address,
            sent_at=mail.sent_at,
            linked_by=how,
            actor=Actor.CODE,
        )
        return _with_stage(
            brain, run, model, skills, mail, app_id=app_id, outcome="linked", how=how
        )
    apps = candidates(store.applications(brain))
    decision = model.decide(
        run,
        match_skill(skills.match, apps, owner_marked=mail.owner_marked),
        match_input(mail, apps),
        item_ref=mail.ref,
    )
    if decision.status is not DecisionStatus.OK or decision.output is None:
        return _not_decided(brain, run, mail, decision, "match")
    answer = str(decision.output["match"])
    if answer == NOT_JOB:
        store.set_mail_status(brain, run, key, NOT_JOB, decided_by="model")
        return Tracked(mail.ref, key, NOT_JOB)
    if answer == NEW:
        return _new_application(brain, run, model, skills, mail)
    app_id = next(a.id for a in apps if candidate_id(a.id) == answer)
    store.link(
        brain,
        run,
        app_id,
        message_id=key,
        sender=mail.sender_address,
        sent_at=mail.sent_at,
        linked_by="model",
        actor=Actor.HUGO,
    )
    return _with_stage(
        brain, run, model, skills, mail, app_id=app_id, outcome="linked", how="model"
    )


def _code_link(brain: Brain, mail: JobMail) -> tuple[int, str] | None:
    thread = store.by_thread(brain, [mail.in_reply_to, *mail.references])
    if thread is not None:
        return thread, "thread"
    if mail.sender_address and not on_platform(mail.domain):
        sender = store.by_sender(brain, mail.sender_address)
        if sender is not None:
            return sender, "sender"
    if company_domain(mail.domain):
        domain = store.by_domain(brain, mail.domain)
        if domain is not None:
            return domain, "domain"
    return None


def _new_application(
    brain: Brain, run: Run, model: ModelClient, skills: JobSkills, mail: JobMail
) -> Tracked:
    decision = model.decide(
        run, skills.new, new_input(mail), checks=[quote_check(mail)], item_ref=mail.ref
    )
    attempts, failed = len(decision.attempts), decision.failed_checks
    if decision.status is not DecisionStatus.OK or decision.output is None:
        tracked = _not_decided(brain, run, mail, decision, "new")
        return Tracked(
            tracked.ref,
            tracked.message_id,
            tracked.outcome,
            quote_attempts=attempts,
            quotes_failed=failed,
        )
    company = " ".join(str(decision.output["company_quote"]).split())
    role = " ".join(str(decision.output["role_quote"]).split())
    company_from = "quote" if company else "sender"
    if not company:
        company = fallback_company(mail)
    app_id = store.create(
        brain,
        run,
        company=company,
        role=role,
        stage="applied",
        source="mail",
        first_seen=mail.sent_at,
        actor=Actor.HUGO,
    )
    brain.log(
        run,
        LogKind.DECISION,
        Actor.CODE,
        item_ref=mail.ref,
        data={"company_from": company_from, "role_quoted": bool(role), "application": app_id},
    )
    store.link(
        brain,
        run,
        app_id,
        message_id=mail.key,
        sender=mail.sender_address,
        sent_at=mail.sent_at,
        linked_by="new",
        actor=Actor.HUGO,
    )
    tracked = _with_stage(brain, run, model, skills, mail, app_id=app_id, outcome="new", how="new")
    return Tracked(
        tracked.ref,
        tracked.message_id,
        tracked.outcome,
        application_id=app_id,
        linked_by="new",
        stage=tracked.stage,
        company_from=company_from,
        quote_attempts=attempts,
        quotes_failed=failed,
    )


def _with_stage(
    brain: Brain,
    run: Run,
    model: ModelClient,
    skills: JobSkills,
    mail: JobMail,
    *,
    app_id: int,
    outcome: str,
    how: str,
) -> Tracked:
    app = store.live_application(brain, app_id)
    decision = model.decide(
        run,
        skills.stage,
        stage_input(mail, app),
        item_ref=mail.ref,
    )
    stage: str | None = None
    if decision.status is DecisionStatus.OK and decision.output is not None:
        stage = str(decision.output["stage"])
        if stage == app.stage:  # the stage it is already at moves nothing
            stage = NO_CHANGE
        if stage != NO_CHANGE:
            store.move_stage(
                brain, run, app.id, stage=stage, message_id=mail.key, sent_at=mail.sent_at
            )
    else:
        _log_not_decided(brain, run, mail, decision, "stage")
    return Tracked(mail.ref, mail.key, outcome, application_id=app.id, linked_by=how, stage=stage)


def _not_decided(brain: Brain, run: Run, mail: JobMail, decision: Decision, what: str) -> Tracked:
    _log_not_decided(brain, run, mail, decision, what)
    if decision.status is DecisionStatus.NEEDS_OWNER:
        store.set_mail_status(brain, run, mail.key, "needs_owner", decided_by="code")
        return Tracked(mail.ref, mail.key, "needs_owner")
    return Tracked(mail.ref, mail.key, "model_error")


def _log_not_decided(brain: Brain, run: Run, mail: JobMail, decision: Decision, what: str) -> None:
    brain.log(
        run,
        LogKind.NEEDS_OWNER if decision.status is DecisionStatus.NEEDS_OWNER else LogKind.OUTCOME,
        Actor.CODE,
        item_ref=mail.ref,
        data={"jobs_decision": what, "status": str(decision.status)},
    )
