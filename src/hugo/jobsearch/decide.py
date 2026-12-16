"""The three narrow model decisions of job tracking, and the code checks around them.

- match (`job-match`): which application an email belongs to, from an enum code builds of the
  candidate ids, plus `new` and `not_job_related`.
- stage (`job-stage`): what stage the email moves the application to, or `no_change`.
- new (`job-new`): for a new application, the company and role as exact quotes. Code checks
  each quote appears verbatim in the sender, subject, or visible text; a quote that does not is
  sent back with the error and retried, then the email needs the owner. An empty quote means the
  email names nothing, and code fills the company from the sender instead.

The email is untrusted data inside the boundary markers, as in triage. The model never writes a
date: code takes every date from the email's headers.
"""

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from hugo.jobsearch.store import STAGES, Application, utc
from hugo.mail.message import MailMessage
from hugo.model.client import Check
from hugo.skills.loader import Skill
from hugo.triage.pipeline import FREE_MAIL_DOMAINS

MATCH_SKILL = "job-match"
STAGE_SKILL = "job-stage"
NEW_SKILL = "job-new"
NEW = "new"
NOT_JOB = "not_job_related"
NO_CHANGE = "no_change"
MAX_CANDIDATES = 15

# Hiring platforms that send mail for many companies: neither their addresses nor their domain
# say which company an email is from, so code never links by them or names a company after them.
PLATFORM_DOMAINS = frozenset(
    {
        "greenhouse.io",
        "greenhouse-mail.io",
        "lever.co",
        "myworkday.com",
        "workday.com",
        "myworkdayjobs.com",
        "ashbyhq.com",
        "smartrecruiters.com",
        "icims.com",
        "jobvite.com",
        "taleo.net",
        "successfactors.com",
        "bamboohr.com",
        "workable.com",
        "workablemail.com",
        "linkedin.com",
        "indeed.com",
        "indeedemail.com",
        "ziprecruiter.com",
        "glassdoor.com",
        "handshake.com",
        "joinhandshake.com",
        "dayforcehcm.com",
        "paylocity.com",
        "adp.com",
        "ultipro.com",
        "oraclecloud.com",
        "breezy.hr",
        "recruitee.com",
        "teamtailor.com",
        "jazzhr.com",
        "applytojob.com",
    }
)


@dataclass(frozen=True)
class JobMail:
    """One email as job tracking sees it: pointers, short fields, and header dates."""

    ref: str  # yahoo:<folder>:<uidvalidity>:<uid>, or an eval row id
    message_id: str
    in_reply_to: str
    references: tuple[str, ...]
    sender_address: str
    sender_name: str
    subject: str
    snippet: str
    sent_at: str  # UTC, from the Date header; "" if it had none
    owner_marked: bool = False  # the owner said it is about their job search

    @property
    def key(self) -> str:
        """The Message-ID, or a stand-in made from the pointer when the email has none."""
        return self.message_id or f"<no-id:{self.ref}>"

    @property
    def domain(self) -> str:
        return self.sender_address.rsplit("@", 1)[-1] if "@" in self.sender_address else ""

    @property
    def from_line(self) -> str:
        address = self.sender_address or "(no address)"
        return f"{self.sender_name} <{address}>" if self.sender_name else address


def job_mail(ref: str, message: MailMessage, *, owner_marked: bool = False) -> JobMail:
    return JobMail(
        ref=ref,
        message_id=message.message_id,
        in_reply_to=message.in_reply_to,
        references=message.references,
        sender_address=message.sender_address,
        sender_name=message.sender_name,
        subject=message.subject,
        snippet=message.snippet,
        sent_at=utc(message.date) if message.date else "",
        owner_marked=owner_marked,
    )


def on_platform(domain: str) -> bool:
    return any(domain == p or domain.endswith("." + p) for p in PLATFORM_DOMAINS)


def company_domain(domain: str) -> bool:
    """Whether mail from `domain` is from one company, so it can link and name an application."""
    return bool(domain) and domain not in FREE_MAIL_DOMAINS and not on_platform(domain)


# --- inputs --------------------------------------------------------------------------------


def email_input(mail: JobMail) -> dict[str, str]:
    return {"from": mail.from_line, "subject": mail.subject, "snippet": mail.snippet}


def candidate_id(app_id: int) -> str:
    return f"app-{app_id}"


def candidates(apps: Sequence[Application]) -> list[Application]:
    """The applications the match decision may answer, most recently active first."""
    return list(apps)[:MAX_CANDIDATES]


def match_input(mail: JobMail, apps: Sequence[Application]) -> dict[str, Any]:
    return {
        "email": email_input(mail),
        "applications": [
            {"id": candidate_id(a.id), "company": a.company, "role": a.role, "stage": a.stage}
            for a in apps
        ],
    }


def match_skill(skill: Skill, apps: Sequence[Application], *, owner_marked: bool) -> Skill:
    """`skill` with an enum of exactly the answers this email may get."""
    answers = [candidate_id(a.id) for a in apps] + [NEW]
    if not owner_marked:
        answers.append(NOT_JOB)
    schema: Mapping[str, Any] = {
        "type": "object",
        "properties": {"match": {"enum": answers}},
        "required": ["match"],
        "additionalProperties": False,
    }
    return dataclasses.replace(skill, output_schema=schema)


def stage_input(mail: JobMail, app: Application) -> dict[str, Any]:
    return {
        "email": email_input(mail),
        "application": {"company": app.company, "role": app.role, "stage": app.stage},
    }


def new_input(mail: JobMail) -> dict[str, Any]:
    return {"email": email_input(mail)}


def _squash(text: str) -> str:
    return " ".join(text.split())


def visible_text(mail: JobMail) -> tuple[str, ...]:
    return (_squash(mail.from_line), _squash(mail.subject), _squash(mail.snippet))


def quote_found(quote: str, mail: JobMail) -> bool:
    wanted = _squash(quote)
    return any(wanted in place for place in visible_text(mail))


def quote_check(mail: JobMail) -> Check:
    """Every non-empty quote must be written, exactly, in the sender, subject, or snippet."""

    def verbatim(output: Mapping[str, Any]) -> list[str]:
        problems = []
        for key, what in (("company_quote", "company"), ("role_quote", "role")):
            quote = str(output.get(key, ""))
            if quote.strip() and not quote_found(quote, mail):
                problems.append(
                    f"{key} {quote!r} is not written exactly in the from line, subject, or "
                    f'snippet: copy the {what} exactly as written there, or answer ""'
                )
        return problems

    return verbatim


def fallback_company(mail: JobMail) -> str:
    """The company when the email names none: the sender's company domain, else the sender's
    display name, else the domain."""
    domain = mail.domain
    if company_domain(domain):
        return _domain_name(domain)
    if mail.sender_name.strip():
        return _squash(mail.sender_name)[:100]
    return domain[:100] or "Unknown company"


def _domain_name(domain: str) -> str:
    parts = domain.split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in ("co", "com", "org", "ac", "net"):
        label = parts[-3]
    else:
        label = parts[-2] if len(parts) >= 2 else parts[0]
    return label[:1].upper() + label[1:]


def stages() -> tuple[str, ...]:
    return (*STAGES, NO_CHANGE)
