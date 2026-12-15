"""Stage 5 commands: review and correct triage, find corrections in the mailbox, and the lessons
learned from them.

    hugo review [--run RUN]
    hugo correct RUN N LABEL [TOPIC] [, N LABEL [TOPIC] ...]
    hugo corrections scan | list
    hugo lesson list | replay ID | promote ID | retire ID | prune [--retire]
"""

import argparse
from typing import TextIO

from hugo.brain.mirror import mirror_after_runs
from hugo.brain.store import Brain, LessonStatus
from hugo.config import DEV_SET, AppConfig
from hugo.evals.dataset import load_eval_set
from hugo.evals.gate import gate
from hugo.evals.report import gate_report
from hugo.evals.run import baseline_run, run_eval, save_run
from hugo.learn.corrections import (
    CorrectionError,
    correct,
    corrections,
    latest_triage_run,
    parse_batch,
    review_items,
)
from hugo.learn.detect import scan_corrections
from hugo.learn.lessons import (
    contradictions,
    latest_replay,
    promote,
    provenance,
    prunable,
    update_candidates,
)
from hugo.learn.replay import ReplayChange, dev_changes, ledger_changes, record_replay
from hugo.mail.imap import connect
from hugo.model.backends import make_backend
from hugo.model.client import ModelClient
from hugo.model.prompt import load_boundary_key
from hugo.model.trace import TraceWriter
from hugo.secrets_env import yahoo_account
from hugo.skills.loader import load_skill
from hugo.triage.pipeline import SKILL_NAME


def add_learn_commands(groups: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    review = groups.add_parser("review", help="the latest dry-run triage decisions, numbered")
    review.add_argument("--run", help="a triage run id (default: the latest dry run)")
    review.set_defaults(handler=review_command)

    fix = groups.add_parser(
        "correct", help="record your labels: hugo correct RUN 3 important orders, 7 promo"
    )
    fix.add_argument("run", help="the triage run id `hugo review` showed")
    fix.add_argument("corrections", nargs="+", help="N LABEL [TOPIC], repeated")
    fix.set_defaults(handler=correct_command)

    found = groups.add_parser("corrections", help="corrections you made").add_subparsers(
        dest="action", required=True
    )
    found.add_parser(
        "scan", help="find mail you moved since Hugo decided (read-only)"
    ).set_defaults(handler=scan_command)
    found.add_parser("list", help="every correction, newest last").set_defaults(
        handler=list_corrections_command
    )

    lesson = groups.add_parser("lesson", help="lessons Hugo has learned").add_subparsers(
        dest="action", required=True
    )
    listed = lesson.add_parser("list", help="lessons, with provenance and fired counts")
    listed.add_argument(
        "--status", choices=[*LessonStatus, "all"], default="all", help="default: all"
    )
    listed.set_defaults(handler=lesson_list_command)
    replay = lesson.add_parser(
        "replay", help="what a rule would change, and the dev eval and gate with it on"
    )
    replay.add_argument("id", type=int)
    replay.set_defaults(handler=lesson_replay_command)
    promoted = lesson.add_parser("promote", help="make a candidate a rule (needs a replay)")
    promoted.add_argument("id", type=int)
    promoted.set_defaults(handler=lesson_promote_command)
    retired = lesson.add_parser("retire", help="retire a lesson")
    retired.add_argument("id", type=int)
    retired.set_defaults(handler=lesson_retire_command)
    pruned = lesson.add_parser("prune", help="promoted lessons that never fired, oldest first")
    pruned.add_argument("--retire", action="store_true", help="retire them, not just list them")
    pruned.set_defaults(handler=lesson_prune_command)


def _open(config: AppConfig) -> Brain:
    return Brain.open(
        config.paths.state_db, after_run=mirror_after_runs(config.paths.memory_mirror)
    )


def review_command(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        run_id = args.run or latest_triage_run(brain)
        items = review_items(brain, run_id)
    finally:
        brain.close()
    print(f"triage run {run_id}: {len(items)} emails", file=out)
    for item in items:
        label = item.label or item.status
        where = item.planned_folder or "stays"
        print(
            f"{item.number:>3}  {label:15} {where:18} {item.sender[:40]:40}  {item.subject[:60]}",
            file=out,
        )
    print(f"\ncorrect with: hugo correct {run_id} N LABEL [TOPIC], N LABEL ...", file=out)
    return 0


def correct_command(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    wanted = parse_batch(args.corrections)
    brain = _open(config)
    try:
        items = {item.number: item for item in review_items(brain, args.run)}
        for number, _, _ in wanted:
            if number not in items:
                raise CorrectionError(f"run {args.run} has no email {number}")
        with brain.run("corrections", dry_run=True) as run:
            for number, label, topic in wanted:
                item = items[number]
                found = correct(brain, run, item, triage_run_id=args.run, label=label, topic=topic)
                print(f"email {number}: {found.describe()} (correction {found.id})", file=out)
                for lesson_id in update_candidates(brain, run, item.sender):
                    print(f"  new candidate lesson {lesson_id} for {item.sender}", file=out)
    finally:
        brain.close()
    return 0


def scan_command(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        mail = connect(
            yahoo_account(config.paths.env_file),
            host=config.mail.host,
            live=False,
            timeout=config.mail.timeout_s,
        )
        try:
            with brain.run("corrections", dry_run=True) as run:
                report = scan_corrections(brain, run, mail)
        finally:
            mail.close()
    finally:
        brain.close()
    print(report.summary(), file=out)
    for found in report.recorded:
        print(f"  correction {found.id}: {found.sender} {found.describe()}", file=out)
    for lesson_id in report.lessons:
        print(f"  new candidate lesson {lesson_id}", file=out)
    return 0


def list_corrections_command(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        found = corrections(brain)
    finally:
        brain.close()
    for c in found:
        print(f"{c.id:>4} {c.at} {c.source:8} {c.sender:40} {c.describe()}", file=out)
    if not found:
        print("no corrections", file=out)
    return 0


def lesson_list_command(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    statuses = tuple(LessonStatus) if args.status == "all" else (LessonStatus(args.status),)
    brain = _open(config)
    try:
        lessons = brain.lessons(statuses=statuses)
        details = {
            lesson.id: (provenance(brain, lesson.id), latest_replay(brain, lesson.id))
            for lesson in lessons
        }
        cancelled = contradictions(brain)
    finally:
        brain.close()
    for lesson in lessons:
        print(
            f"{lesson.id:>4} {lesson.status:9} {lesson.kind:8} {lesson.scope}  {lesson.statement}",
            file=out,
        )
        print(
            f"     from {lesson.produced_by}, runs {', '.join(lesson.run_ids)}, "
            f"fired {lesson.fired_count}",
            file=out,
        )
        found, replay = details[lesson.id]
        if found.corrections:
            print(
                f"     corrections {', '.join(map(str, found.corrections))}, emails "
                f"{', '.join(found.message_ids) or 'without Message-ID'}",
                file=out,
            )
        if replay is not None:
            verdict = "passed" if replay["gate_passed"] else "failed"
            print(
                f"     replay {replay['id']}: gate {verdict} on {replay['skill']} "
                f"v{replay['skill_version']} (eval {replay['eval_run']}), changed "
                f"{replay['changed']}, {replay['uncorrected']} you did not correct",
                file=out,
            )
    if not lessons:
        print("no lessons", file=out)
    for item in cancelled:
        print(f"cancelled: {item.describe()}", file=out)
    return 0


def lesson_replay_command(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    eval_dir = config.paths.eval_set_dir(DEV_SET)
    eval_set = load_eval_set(eval_dir, DEV_SET)
    baseline = baseline_run(eval_dir, DEV_SET)
    brain = _open(config)
    try:
        lesson = next((x for x in brain.lessons() if x.id == args.id), None)
        if lesson is None:
            raise CorrectionError(f"no lesson {args.id}")
        try:
            changes = [*ledger_changes(brain, lesson), *dev_changes(lesson, eval_set, baseline)]
        except ValueError as exc:
            raise CorrectionError(str(exc)) from None
        _print_changes(changes, out)
        skill = load_skill(config.paths.skills_dir, SKILL_NAME, owner=brain.owner().display_name)
        model = ModelClient(
            make_backend(config.model),
            max_retries=config.limits.max_retries,
            boundary_key=load_boundary_key(config.paths.boundary_key),
            brain=brain,
            traces=TraceWriter(config.paths.traces_dir),
        )
        print(
            f"\nscoring the {len(eval_set.emails)} dev emails with lesson {lesson.id} on",
            file=out,
            flush=True,
        )
        record = run_eval(
            brain,
            model,
            skill,
            eval_set,
            name=f"replay-lesson-{lesson.id}",
            think=None,
            extra_rules=[lesson],
        )
        save_run(eval_dir, record)
        result = gate(baseline, record)
        for line in gate_report(result, len(eval_set.emails), record["answer_key"], DEV_SET):
            print(line, file=out)
        with brain.run("lesson-replay", dry_run=True) as run:
            replay_id = record_replay(
                brain,
                run,
                lesson,
                skill=skill.name,
                skill_version=skill.version,
                eval_run=record["id"],
                result=result,
                changes=changes,
            )
    finally:
        brain.close()
    print(f"replay {replay_id} saved: gate {'passed' if result.passed else 'failed'}", file=out)
    return 0


def _print_changes(changes: list[ReplayChange], out: TextIO) -> None:
    if not changes:
        print("the rule changes no email in the ledger or the dev set", file=out)
        return
    print(f"{len(changes)} email(s) would change:", file=out)
    for change in changes:
        owner = change.owner or "no correction"
        what = (
            f"{change.old or 'undecided'} -> {change.new}"
            if change.action is None
            else f"{change.old} in spam: {change.action}"
        )
        print(
            f"  {change.where:6} {change.ref:40} {what}   owner: {owner}  [{change.verdict}]",
            file=out,
        )
    fixes = sum(1 for c in changes if c.verdict == "fix")
    wrong = sum(1 for c in changes if c.verdict == "wrong")
    uncorrected = sum(1 for c in changes if c.verdict == "uncorrected")
    print(f"fixes {fixes}, wrong {wrong}, changed without a correction {uncorrected}", file=out)


def lesson_promote_command(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        skill = load_skill(config.paths.skills_dir, SKILL_NAME, owner=brain.owner().display_name)
        with brain.run("lessons", dry_run=True) as run:
            promote(brain, run, args.id, skill=skill.name, skill_version=skill.version)
    finally:
        brain.close()
    print(f"lesson {args.id} promoted: code now applies it in triage", file=out)
    return 0


def lesson_retire_command(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        with brain.run("lessons", dry_run=True) as run:
            brain.retire_lesson(run, args.id)
    finally:
        brain.close()
    print(f"lesson {args.id} retired", file=out)
    return 0


def lesson_prune_command(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        found = prunable(brain)
        for lesson in found:
            print(
                f"{lesson.id:>4} promoted {lesson.promoted_at}, never fired  {lesson.statement}",
                file=out,
            )
        if args.retire and found:
            with brain.run("lessons", dry_run=True) as run:
                for lesson in found:
                    brain.retire_lesson(run, lesson.id, why="pruned: it never fired")
    finally:
        brain.close()
    if not found:
        print("no promoted lesson is unused", file=out)
    elif args.retire:
        print(f"retired {len(found)} lesson(s)", file=out)
    else:
        print("retire them with: hugo lesson prune --retire", file=out)
    return 0
