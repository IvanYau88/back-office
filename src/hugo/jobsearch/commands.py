"""`hugo jobs`: the owner's view of the job search, the owner's edits, and a tracking run.

Every edit here is the owner's: it is logged as a correction, and it wins over what tracking
decided (`store`). `hugo jobs track` reads mail read-only, like a triage dry run.
"""

import argparse
from typing import Any, TextIO

from hugo.brain.mirror import mirror_after_runs
from hugo.brain.store import Actor, Brain, now_iso
from hugo.config import AppConfig
from hugo.jobsearch import evals, store
from hugo.jobsearch.run import job_skills, track_ledger
from hugo.model.client import ModelClient
from hugo.runtime.clock import system_clock
from hugo.wiring import mail_client, model_client

JOBS_SKILL = "jobs"


def add_jobs_commands(groups: Any) -> None:
    jobs = groups.add_parser("jobs", help="the job search: applications and their emails")
    sub = jobs.add_subparsers(dest="action", required=True)

    listing = sub.add_parser("list", help="applications, most recently active first")
    listing.add_argument("--all", action="store_true", help="also closed and merged ones")
    listing.set_defaults(handler=_list)

    show = sub.add_parser("show", help="one application and the emails behind it")
    show.add_argument("id", type=int)
    show.set_defaults(handler=_show)

    add = sub.add_parser("add", help="add an application by hand")
    add.add_argument("--company", required=True)
    add.add_argument("--role", default="")
    add.add_argument("--stage", default="applied", choices=store.BOARD_STAGES)
    add.add_argument("--next-step", help="when the next step is due, YYYY-MM-DD")
    add.add_argument("--notes", default="")
    add.set_defaults(handler=_add)

    edit = sub.add_parser("set", help="change an application; your edits win over Hugo's")
    edit.add_argument("id", type=int)
    edit.add_argument("--stage", choices=store.BOARD_STAGES)
    edit.add_argument("--company")
    edit.add_argument("--role")
    edit.add_argument("--next-step", help='YYYY-MM-DD, or "" to clear it')
    edit.add_argument("--notes")
    edit.set_defaults(handler=_set)

    link = sub.add_parser("link", help="link an email, by Message-ID, to an application")
    link.add_argument("message_id")
    link.add_argument("id", type=int)
    link.set_defaults(handler=_link)

    unlink = sub.add_parser("unlink", help="take an email off its application for good")
    unlink.add_argument("message_id")
    unlink.set_defaults(handler=_unlink)

    merge = sub.add_parser("merge", help="merge application B into application A")
    merge.add_argument("a", type=int)
    merge.add_argument("b", type=int)
    merge.set_defaults(handler=_merge)

    track = sub.add_parser("track", help="track undecided important mail now (read-only)")
    track.set_defaults(handler=_track)

    export = sub.add_parser("export", help="write the job-tracking eval set to data/eval/jobs/")
    export.add_argument("--force", action="store_true", help="replace it, keeping a backup")
    export.set_defaults(handler=_export)

    scored = sub.add_parser("eval", help="score job tracking on the labelled set")
    scored.set_defaults(handler=_eval)


def _open(config: AppConfig) -> Brain:
    return Brain.open(
        config.paths.state_db, after_run=mirror_after_runs(config.paths.memory_mirror)
    )


def _day(text: str | None) -> str:
    return text[:10] if text else "-"


def _list(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        apps = store.applications(brain, include_merged=args.all)
    finally:
        brain.close()
    shown = [a for a in apps if args.all or a.open]
    if not shown:
        print("no open applications" if not args.all else "no applications", file=out)
        return 0
    print(
        f"{'id':>4}  {'stage':<12} {'last news':<10}  {'next step':<10}  company / role", file=out
    )
    for app in shown:
        name = app.company + (f" / {app.role}" if app.role else "")
        merged = f"  (merged into {app.merged_into})" if app.merged_into else ""
        print(
            f"{app.id:>4}  {app.stage:<12} {_day(app.last_activity):<10}  "
            f"{_day(app.next_step_due):<10}  {name}{merged}",
            file=out,
        )
    return 0


def _show(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        app = store.application(brain, args.id)
        emails = store.emails_of(brain, app.id)
        subjects = {
            row["message_id"]: row["subject"]
            for row in brain.conn.execute(
                "SELECT message_id, subject FROM messages WHERE message_id IN "
                f"({','.join('?' * len(emails))}) ORDER BY id",
                [e.message_id for e in emails],
            )
        }
    finally:
        brain.close()
    yours = sorted(app.owner_set)
    print(f"application {app.id}: {app.company}" + (f" / {app.role}" if app.role else ""), file=out)
    print(f"  stage        {app.stage}", file=out)
    print(f"  first seen   {_day(app.first_seen)}", file=out)
    print(f"  last news    {_day(app.last_activity)}", file=out)
    print(f"  next step    {_day(app.next_step_due)}", file=out)
    print(f"  from         {'you' if app.source == 'owner' else 'mail'}", file=out)
    if app.notes:
        print(f"  notes        {app.notes}", file=out)
    if yours:
        print(f"  you set      {', '.join(yours)}", file=out)
    if app.merged_into:
        print(f"  merged into  {app.merged_into}", file=out)
    print(f"emails ({len(emails)}):", file=out)
    for email in emails:
        change = f"  {email.stage_before} -> {email.stage_after}" if email.stage_after else ""
        subject = subjects.get(email.message_id, "")
        print(f"  {_day(email.sent_at)}  {email.linked_by:<7} {email.sender}{change}", file=out)
        print(f"      {subject or '(not in the ledger)'}  {email.message_id}", file=out)
    return 0


def _add(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        with brain.run(JOBS_SKILL, dry_run=False) as run:
            app_id = store.create(
                brain,
                run,
                company=args.company,
                role=args.role,
                stage=args.stage,
                source="owner",
                first_seen=now_iso(),
                actor=Actor.OWNER,
                notes=args.notes,
            )
            if args.next_step:
                store.owner_edit(brain, run, app_id, next_step_due=args.next_step)
    finally:
        brain.close()
    print(f"application {app_id} added", file=out)
    return 0


def _set(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        with brain.run(JOBS_SKILL, dry_run=False) as run:
            app = store.owner_edit(
                brain,
                run,
                args.id,
                stage=args.stage,
                company=args.company,
                role=args.role,
                next_step_due=args.next_step,
                notes=args.notes,
            )
    finally:
        brain.close()
    print(f"application {app.id} changed: {app.company}, {app.stage}", file=out)
    return 0


def _link(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        with brain.run(JOBS_SKILL, dry_run=False) as run:
            store.owner_link(brain, run, args.id, message_id=args.message_id)
    finally:
        brain.close()
    print(f"email linked to application {args.id}", file=out)
    return 0


def _unlink(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        with brain.run(JOBS_SKILL, dry_run=False) as run:
            app_id = store.owner_unlink(brain, run, message_id=args.message_id)
    finally:
        brain.close()
    print(f"email taken off application {app_id}; Hugo will not link it again", file=out)
    return 0


def _merge(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        with brain.run(JOBS_SKILL, dry_run=False) as run:
            app = store.owner_merge(brain, run, args.a, args.b)
    finally:
        brain.close()
    print(f"application {args.b} merged into {app.id}", file=out)
    return 0


def _track(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        model = model_client(config, brain)
        model.verify_local()
        mail = mail_client(config, live=False)
        try:
            with brain.run(JOBS_SKILL, dry_run=True) as run:
                report = track_ledger(brain, run, model, mail, config, now=system_clock())
        finally:
            mail.close()
    finally:
        brain.close()
    print(report.summary(), file=out)
    print(f"run {run.id}", file=out)
    return 0


def _export(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        mail = mail_client(config, live=False)
        try:
            count = evals.export(
                brain,
                mail,
                eval_dir=config.paths.eval_dir,
                dev_csv=config.paths.eval_dir / evals.CSV_NAME,
                force=args.force,
            )
        finally:
            mail.close()
    finally:
        brain.close()
    folder = evals.set_dir(config.paths.eval_dir)
    print(f"{count} emails written to {folder / evals.CSV_NAME}", file=out)
    print(
        "label each: application (your own name for it, or none), stage (or no_change), "
        "and company and role on an application's first email",
        file=out,
    )
    return 0


def _eval(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        skills = job_skills(brain, config)
        result, path = evals.run_eval(
            brain,
            lambda temp: _verified(model_client(config, temp)),
            skills,
            eval_dir=config.paths.eval_dir,
        )
    finally:
        brain.close()
    for line in result.lines():
        print(line, file=out)
    print(f"saved {path}", file=out)
    return 0


def _verified(model: ModelClient) -> ModelClient:
    model.verify_local()
    return model
