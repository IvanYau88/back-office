"""The job-tracking eval: `hugo jobs export` writes the set, `hugo jobs eval` scores it.

The set is every email the ledger labelled important plus the dev set's emails the owner gave
the topic recruiting, read read-only from the mailbox, in `data/eval/jobs/`:

- `emails.csv`, for the owner: id, date, sender, subject, snippet, and four empty columns.
  `application` is the owner's own short name for the application an email belongs to (any
  words, the same for every email of one application), or `none` when it is not about the job
  search. `stage` is what the email moved it to, one of the stages or `no_change`. `company` and
  `role` are the owner's names for a new application, on its first email.
- `emails.jsonl`, what tracking reads for each email, so a scored run needs no mail server.

Scoring runs tracking over the set in a fresh, temporary brain, oldest email first, so the
owner's real applications are never touched. Match is right when Hugo groups an email the way
the owner did: not job related when the owner wrote none, a new application on the first email
of an owner's application, and the same application as that one's earlier emails after.
"""

import csv
import json
import os
import tempfile
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hugo.brain.mailstate import ACCOUNT
from hugo.brain.store import Brain
from hugo.jobsearch.decide import NO_CHANGE, JobMail
from hugo.jobsearch.sources import Pointer, read
from hugo.jobsearch.store import STAGES
from hugo.jobsearch.tracker import JobSkills, Tracked, track
from hugo.mail.imap import MailClient
from hugo.model.client import ModelClient

SET_NAME = "jobs"
CSV_NAME = "emails.csv"
INPUTS_NAME = "emails.jsonl"
COLUMNS = ("id", "date", "from", "subject", "snippet", "application", "stage", "company", "role")
NOT_JOB = "none"
CSV_SNIPPET_CHARS = 300


class JobsEvalError(Exception):
    """The set would overwrite labels, is missing, or is not fully labelled."""


def set_dir(eval_dir: Path) -> Path:
    return eval_dir / SET_NAME


def export_pointers(brain: Brain, dev_csv: Path) -> list[Pointer]:
    """Every important email in the ledger, and every dev-set email with topic recruiting."""
    seen: dict[tuple[str, int, int], Pointer] = {}
    for row in brain.conn.execute(
        "SELECT folder, uidvalidity, uid, message_id FROM messages m WHERE account = ? "
        "AND label = 'important' AND message_id != '' "
        "AND id = (SELECT max(id) FROM messages m2 WHERE m2.message_id = m.message_id) "
        "ORDER BY sent_at",
        (ACCOUNT,),
    ):
        key = (row["folder"], row["uidvalidity"], row["uid"])
        seen[key] = Pointer(*key, row["message_id"], owner_marked=False)
    if dev_csv.exists():
        with dev_csv.open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                if (row.get("topic") or "").strip() != "recruiting":
                    continue
                account, folder, uidvalidity, uid = row["id"].rsplit(":", 3)
                if account != ACCOUNT:
                    continue
                key = (folder, int(uidvalidity), int(uid))
                seen.setdefault(key, Pointer(*key, "", owner_marked=False))
    return list(seen.values())


def export(brain: Brain, mail: MailClient, *, eval_dir: Path, dev_csv: Path, force: bool) -> int:
    """Write the set; returns how many emails it holds. Never overwrites labels unless asked."""
    folder = set_dir(eval_dir)
    csv_path, inputs_path = folder / CSV_NAME, folder / INPUTS_NAME
    if csv_path.exists() and not force:
        raise JobsEvalError(f"{csv_path} exists and may hold labels: pass --force to replace it")
    pointers = export_pointers(brain, dev_csv)
    mails = read(mail, pointers)  # a dev-set pointer has no Message-ID to check
    mails.sort(key=lambda m: (m.sent_at or "9999", m.ref))
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if csv_path.exists():
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        csv_path.rename(csv_path.with_name(f"{CSV_NAME}.bak-{stamp}"))
    with _private(csv_path) as handle:
        writer = csv.writer(handle)
        writer.writerow(COLUMNS)
        for m in mails:
            writer.writerow(
                [
                    m.ref,
                    m.sent_at,
                    m.from_line,
                    m.subject,
                    m.snippet[:CSV_SNIPPET_CHARS],
                    "",
                    "",
                    "",
                    "",
                ]
            )
    with _private(inputs_path) as handle:
        for m in mails:
            handle.write(json.dumps(asdict(m), ensure_ascii=False) + "\n")
    return len(mails)


def _private(path: Path) -> Any:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    return os.fdopen(fd, "w", encoding="utf-8", newline="")


# --- scoring -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Label:
    application: str  # the owner's own name, or none
    stage: str
    company: str
    role: str


def load_set(eval_dir: Path) -> tuple[list[JobMail], dict[str, Label]]:
    folder = set_dir(eval_dir)
    csv_path, inputs_path = folder / CSV_NAME, folder / INPUTS_NAME
    if not csv_path.exists() or not inputs_path.exists():
        raise JobsEvalError("no jobs set: run hugo jobs export first")
    mails = []
    with inputs_path.open(encoding="utf-8") as handle:
        for line in handle:
            data = json.loads(line)
            data["references"] = tuple(data["references"])
            mails.append(JobMail(**data))
    labels: dict[str, Label] = {}
    with csv_path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            application = row["application"].strip()
            if not application:
                continue
            stage = row["stage"].strip().lower() or NO_CHANGE
            if application.lower() == NOT_JOB:
                application, stage = NOT_JOB, NO_CHANGE
            elif stage not in (*STAGES, NO_CHANGE):
                raise JobsEvalError(f"{row['id']}: {stage!r} is not a stage or no_change")
            labels[row["id"]] = Label(
                application, stage, row["company"].strip(), row["role"].strip()
            )
    return [m for m in mails if m.ref in labels], labels


@dataclass
class Score:
    emails: int = 0
    match_right: int = 0
    job_emails: int = 0  # the owner says it is about the job search
    stage_right: int = 0
    stage_asked: int = 0  # job emails Hugo linked, so it decided a stage
    new_apps: int = 0  # applications Hugo created
    quotes_first_try: int = 0
    quotes_verified: int = 0
    company_from_quote: int = 0
    company_right: int = 0
    role_right: int = 0
    owner_first: int = 0  # first emails of the owner's applications, with company or role
    needs_owner: int = 0
    model_errors: int = 0

    def lines(self) -> list[str]:
        def pct(n: int, d: int) -> str:
            return f"{n}/{d} ({100 * n / d:.0f}%)" if d else "0/0"

        return [
            f"emails {self.emails}, job related by the owner {self.job_emails}",
            f"match accuracy {pct(self.match_right, self.emails)}",
            f"stage accuracy {pct(self.stage_right, self.stage_asked)} of linked job emails",
            f"new applications {self.new_apps}: quotes verified first try "
            f"{pct(self.quotes_first_try, self.new_apps)}, verified in the end "
            f"{pct(self.quotes_verified, self.new_apps)}, company quoted "
            f"{pct(self.company_from_quote, self.new_apps)}",
            f"company agrees with the owner {pct(self.company_right, self.owner_first)}, "
            f"role {pct(self.role_right, self.owner_first)}",
            f"needs the owner {self.needs_owner}, model errors {self.model_errors}",
        ]


def score(
    mails: Sequence[JobMail], labels: dict[str, Label], results: Sequence[Tracked], brain: Brain
) -> tuple[Score, list[dict[str, Any]]]:
    by_ref = {r.ref: r for r in results}
    result = Score()
    owner_of_app: dict[int, str] = {}  # Hugo's application -> the owner's name for it
    seen_owner: set[str] = set()
    rows: list[dict[str, Any]] = []
    for m in sorted(mails, key=lambda x: (x.sent_at or "9999", x.ref)):
        label, got = labels[m.ref], by_ref[m.ref]
        result.emails += 1
        result.needs_owner += got.outcome == "needs_owner"
        result.model_errors += got.outcome == "model_error"
        first = label.application not in seen_owner and label.application != NOT_JOB
        right = _match_right(label, got, first=first, owner_of_app=owner_of_app)
        if got.application_id is not None and got.application_id not in owner_of_app:
            owner_of_app[got.application_id] = label.application
        result.match_right += right
        stage_right = None
        if label.application != NOT_JOB:
            result.job_emails += 1
            seen_owner.add(label.application)
            if got.stage is not None:
                result.stage_asked += 1
                # A new application starts at applied, so on its first email no_change and
                # applied say the same thing, from Hugo and from the owner.
                hugo = "applied" if got.outcome == "new" and got.stage == NO_CHANGE else got.stage
                owner = "applied" if first and label.stage == NO_CHANGE else label.stage
                stage_right = hugo == owner
                result.stage_right += stage_right
        if got.outcome == "new":
            result.new_apps += 1
            result.quotes_first_try += got.quotes_failed == 0
            result.quotes_verified += 1
            result.company_from_quote += got.company_from == "quote"
        elif got.quote_attempts:
            result.new_apps += 1
        if first and (label.company or label.role):
            result.owner_first += 1
            if got.outcome == "new" and got.application_id is not None:
                row = brain.conn.execute(
                    "SELECT company, role FROM applications WHERE id = ?", (got.application_id,)
                ).fetchone()
                if row is not None:
                    result.company_right += _same(row["company"], label.company)
                    result.role_right += _same(row["role"], label.role)
        rows.append(
            {
                "id": m.ref,
                "match_right": right,
                "outcome": got.outcome,
                "linked_by": got.linked_by,
                "stage": got.stage,
                "stage_right": stage_right,
            }
        )
    return result, rows


def _match_right(
    label: Label, got: Tracked, *, first: bool, owner_of_app: dict[int, str]
) -> bool:
    if label.application == NOT_JOB:
        return got.outcome == "not_job_related"
    if got.application_id is None:
        return False
    if first:
        return got.outcome == "new"
    return owner_of_app.get(got.application_id) == label.application


def _same(a: str, b: str) -> bool:
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


def run_eval(
    owner_brain: Brain,
    make_model: Any,
    skills: JobSkills,
    *,
    eval_dir: Path,
) -> tuple[Score, Path]:
    """Score the set in a throwaway brain and save the result under `jobs/runs/`."""
    mails, labels = load_set(eval_dir)
    if not mails:
        raise JobsEvalError("no labelled emails in the jobs set yet")
    owner = owner_brain.owner()
    with tempfile.TemporaryDirectory() as tmp:
        brain = Brain.open(Path(tmp) / "eval.db")
        try:
            if owner.display_name or owner.mail_address:
                with brain.run("jobs-eval", dry_run=True) as run:
                    brain.set_owner(
                        run, display_name=owner.display_name, mail_address=owner.mail_address
                    )
            model: ModelClient = make_model(brain)
            with brain.run("jobs-eval", dry_run=True) as run:
                report = track(brain, run, model, skills, mails)
                run_id = run.id
            result, rows = score(mails, labels, report.emails, brain)
        finally:
            brain.close()
    runs = set_dir(eval_dir) / "runs"
    runs.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = runs / f"{run_id}.json"
    with _private(path) as handle:
        json.dump({"score": asdict(result), "emails": rows}, handle, indent=1)
    return result, path
