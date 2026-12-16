"""Job tracking over the ledger, as `hugo jobs track` and the runtime run it: always read-only."""

from datetime import datetime

from hugo.brain.store import Brain, Run
from hugo.config import AppConfig
from hugo.jobsearch import sources
from hugo.jobsearch.followup import schedule_followups
from hugo.jobsearch.tracker import JobSkills, TrackReport, load_job_skills, track
from hugo.mail.imap import MailClient
from hugo.model.client import ModelClient
from hugo.skills.loader import load_skill


def job_skills(brain: Brain, config: AppConfig) -> JobSkills:
    owner = brain.owner().display_name
    return load_job_skills(lambda name: load_skill(config.paths.skills_dir, name, owner=owner))


def track_ledger(
    brain: Brain,
    run: Run,
    model: ModelClient,
    mail: MailClient,
    config: AppConfig,
    *,
    now: datetime,
) -> TrackReport:
    """Track the ledger's undecided mail, then set each application's follow-up timer."""
    skills = job_skills(brain, config)
    pointers = sources.to_track(brain)
    report = track(brain, run, model, skills, sources.read(mail, pointers)) if pointers else None
    schedule_followups(brain, run, quiet_days=config.jobs.quiet_days, now=now)
    return report or TrackReport()
