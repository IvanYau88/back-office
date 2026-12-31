"""The `hugo` command.

Every command that changes memory runs inside a logged run with the skill name `cli`, so the
raw log shows each change and who made it, and `MEMORY.md` is rebuilt when it finishes.
Read-only commands open the brain but start no run.

Exit codes: 0 done, 1 refused (bad input or a rule said no), 2 bad config.
"""

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path
from typing import Any, TextIO

from hugo.board.commands import add_board_commands
from hugo.board.server import BoardTokenError
from hugo.brain.db import BrainError
from hugo.brain.mirror import mirror_after_runs, write_mirror
from hugo.brain.retrieval import recall
from hugo.brain.scopes import ScopeError
from hugo.brain.store import Brain, FactStatus
from hugo.config import DEV_SET, TEST_SET, AppConfig, ConfigError, load_config
from hugo.evals.commands import add_eval_commands, set_argument
from hugo.evals.dataset import EvalError
from hugo.jobsearch.commands import add_jobs_commands
from hugo.jobsearch.evals import JobsEvalError
from hugo.learn.commands import add_learn_commands
from hugo.mail.imap import MailClient, MailError
from hugo.mail.policy import MailPolicyError
from hugo.mail.received import read_day, save_day
from hugo.model.backends import LlamaServerBackend, make_backend
from hugo.model.client import DecisionStatus, ModelClient
from hugo.model.http import ModelError
from hugo.model.prompt import BoundaryKeyError, load_boundary_key
from hugo.model.selfcheck import run_selfcheck
from hugo.model.trace import TraceWriter
from hugo.money.commands import MoneyError, add_money_commands
from hugo.money.holdings import HoldingsError
from hugo.money.screen import RulesError
from hugo.notify.policy import NotifyPolicyError
from hugo.runtime.clock import system_clock
from hugo.runtime.commands import add_runtime_commands
from hugo.screens.commands import ScreenEvalError, add_screens_commands
from hugo.secrets_env import SecretsError
from hugo.setup import ConsoleTerminal, SetupError, run_setup, show_profile
from hugo.skills.loader import SkillError, load_skill, skill_names
from hugo.triage.export import ExportError, export_for_labelling, label_help
from hugo.triage.export_add import Quotas, add_to_export
from hugo.triage.export_held_out import export_held_out
from hugo.triage.pipeline import (
    SKILL_NAME,
    LookingUpSenders,
    Progress,
    ReadingFolder,
    run_triage,
)
from hugo.voice.commands import add_voice_commands
from hugo.voice.files import VoiceFilesError
from hugo.wiring import mail_client, model_client

DEFAULT_CONFIG = Path("hugo.toml")
CLI_SKILL = "cli"

type Command = Callable[[argparse.Namespace, AppConfig, TextIO], int]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hugo", description="Hugo, a personal life-admin agent.")
    parser.add_argument(
        "--config", type=Path, default=DEFAULT_CONFIG, help="config file (default: ./hugo.toml)"
    )
    groups = parser.add_subparsers(dest="group", required=True)

    setup = groups.add_parser(
        "setup", help="first run: your name and Yahoo login, asked in this terminal"
    )
    setup.add_argument("--show", action="store_true", help="print the saved profile only")
    setup.add_argument("--name", help="your name, set without asking")
    setup.add_argument(
        "--keep-env", action="store_true", help="keep the login in .env as it is, without asking"
    )
    setup.set_defaults(handler=_setup)

    brain = groups.add_parser("brain", help="the state.db file").add_subparsers(
        dest="action", required=True
    )
    brain.add_parser("init", help="create data/state.db and MEMORY.md").set_defaults(
        handler=_brain_init
    )
    brain.add_parser("status", help="row counts and recent runs").set_defaults(
        handler=_brain_status
    )

    log = groups.add_parser("log", help="show the raw log, newest last")
    log.add_argument("--run", help="only this run id")
    log.add_argument("--limit", type=int, default=30, help="entries to show (default: 30)")
    log.set_defaults(handler=_log)

    fact = groups.add_parser("fact", help="facts you state or approve").add_subparsers(
        dest="action", required=True
    )
    add = fact.add_parser("add", help="state a fact; it is approved as written")
    add.add_argument("statement")
    add.add_argument("--scope", default="general", help="general, sender:<address>, ...")
    add.set_defaults(handler=_fact_add)
    listing = fact.add_parser("list", help="approved facts, or every fact with --all")
    listing.add_argument("--all", action="store_true")
    listing.set_defaults(handler=_fact_list)
    for name, handler in (("approve", _fact_approve), ("retire", _fact_retire)):
        sub = fact.add_parser(name, help=f"{name} one fact by id")
        sub.add_argument("id", type=int)
        sub.set_defaults(handler=handler)

    add_learn_commands(groups)
    add_runtime_commands(groups)
    add_board_commands(groups)
    add_jobs_commands(groups)
    add_money_commands(groups)
    add_screens_commands(groups)
    add_voice_commands(groups)

    memory = groups.add_parser("memory", help="the memory mirror and recall").add_subparsers(
        dest="action", required=True
    )
    memory.add_parser("mirror", help="rebuild data/MEMORY.md now").set_defaults(handler=_mirror)
    recalled = memory.add_parser("recall", help="what the retrieval gate gives one call")
    recalled.add_argument("skill")
    recalled.add_argument("--sender", help="the sender address of the email")
    recalled.set_defaults(handler=_recall)

    model = groups.add_parser("model", help="the local model").add_subparsers(
        dest="action", required=True
    )
    checked = model.add_parser(
        "check", help="prove the model is local and answers in the schema, and time it"
    )
    checked.add_argument("--think", action="store_true", help="ask the model to think first")
    checked.set_defaults(handler=_model_check)

    _add_mail_commands(groups)
    add_eval_commands(groups)

    skill = groups.add_parser("skill", help="skill files").add_subparsers(
        dest="action", required=True
    )
    skill.add_parser("list", help="skill files by name").set_defaults(handler=_skill_list)
    check = skill.add_parser("check", help="check skill files against the format")
    check.add_argument("names", nargs="*", help="default: every skill")
    check.set_defaults(handler=_skill_check)
    return parser


def _add_mail_commands(groups: Any) -> None:
    mail = groups.add_parser("mail", help="the Yahoo mailbox, read-only").add_subparsers(
        dest="action", required=True
    )
    mail.add_parser("folders", help="list folders and which ones triage reads").set_defaults(
        handler=_mail_folders
    )
    received = mail.add_parser("received", help="store one day's arrivals for The Hub's Email page")
    received.add_argument("--day", help="YYYY-MM-DD in your time zone (default: today)")
    received.set_defaults(handler=_mail_received)
    export = mail.add_parser("export", help="write recent emails to data/eval/ for labelling")
    set_argument(export, "which set to write")
    export.add_argument(
        "--min",
        type=int,
        default=60,
        help="with --set test: write nothing unless this many new emails arrived (default: 60)",
    )
    export.add_argument("--inbox", type=int, default=80, help="newest inbox emails (default: 80)")
    export.add_argument("--spam", type=int, default=20, help="newest spam emails (default: 20)")
    mode = export.add_mutually_exclusive_group()
    mode.add_argument(
        "--force", action="store_true", help="replace an existing export, keeping a backup"
    )
    mode.add_argument(
        "--add",
        action="store_true",
        help="append emails the newest-first export misses; existing rows and labels stay",
    )
    quotas = Quotas()
    for flag, default, what in (
        ("--from-sent", quotas.sent_contact, "emails from people you have written to"),
        ("--first-contact", quotas.first_contact, "first emails from new, non-list senders"),
        ("--archive", quotas.archive, "emails from the Archive folder"),
        ("--older-inbox", quotas.older_inbox, "inbox emails from before the set"),
        ("--scan", quotas.scan, "messages to read from each folder to choose from"),
    ):
        export.add_argument(
            flag, type=int, default=default, help=f"with --add: {what} (default: {default})"
        )
    export.set_defaults(handler=_mail_export)

    triage = groups.add_parser("triage", help="label recent mail; a dry run unless --live")
    triage.add_argument("--limit", type=int, help="inbox emails to read (default: from config)")
    triage.add_argument("--spam-limit", type=int, help="spam emails to read (default: config)")
    triage.add_argument(
        "--live",
        action="store_true",
        help="move mail into Hugo/ folders; needs allow_moves = true in hugo.toml",
    )
    triage.set_defaults(handler=_triage)


def main(argv: Sequence[str] | None = None, out: TextIO | None = None) -> int:
    stream = out or sys.stdout
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    command: Command = args.handler
    try:
        return command(args, config, stream)
    except (
        BrainError,
        ScopeError,
        SkillError,
        ModelError,
        MailError,
        MailPolicyError,
        SecretsError,
        ExportError,
        BoundaryKeyError,
        EvalError,
        SetupError,
        NotifyPolicyError,
        BoardTokenError,
        JobsEvalError,
        MoneyError,
        HoldingsError,
        RulesError,
        ScreenEvalError,
        VoiceFilesError,
    ) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1


def _open(config: AppConfig) -> Brain:
    return Brain.open(
        config.paths.state_db, after_run=mirror_after_runs(config.paths.memory_mirror)
    )


def _setup(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    if args.show:
        if args.name is not None or args.keep_env:
            raise SetupError("--show only prints: use it without --name or --keep-env")
        return show_profile(config, out)
    return run_setup(config, out, ConsoleTerminal(), name=args.name, keep_env=args.keep_env)


def _brain_init(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        mirror = write_mirror(brain, config.paths.memory_mirror)
    finally:
        brain.close()
    print(f"brain ready: {config.paths.state_db}", file=out)
    print(f"memory mirror: {mirror}", file=out)
    return 0


def _brain_status(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        for table in ("runs", "raw_log", "episodes", "facts", "lessons"):
            count = brain.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            print(f"{table:9} {count}", file=out)
        rows = brain.conn.execute(
            "SELECT id, skill, dry_run, status FROM runs ORDER BY rowid DESC LIMIT 5"
        ).fetchall()
        for row in rows:
            mode = "dry run" if row["dry_run"] else "live"
            print(f"  {row['id']}  {row['skill']}  {mode}  {row['status']}", file=out)
    finally:
        brain.close()
    return 0


def _log(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    if args.limit < 1:
        raise BrainError("--limit must be at least 1")
    query = "SELECT * FROM raw_log"
    params: tuple[object, ...] = ()
    if args.run:
        query += " WHERE run_id = ?"
        params = (args.run,)
    query += " ORDER BY id DESC LIMIT ?"
    brain = _open(config)
    try:
        rows = brain.conn.execute(query, (*params, args.limit)).fetchall()
    finally:
        brain.close()
    for row in reversed(rows):
        item = f" {row['item_ref']}" if row["item_ref"] else ""
        print(
            f"{row['id']:>5} {row['at']} {row['run_id']} {row['kind']} {row['actor']}{item} "
            f"{row['data']}",
            file=out,
        )
    return 0


def _fact_add(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        with brain.run(CLI_SKILL, dry_run=False) as run:
            fact_id = brain.state_fact(run, args.statement, scope=args.scope)
    finally:
        brain.close()
    print(f"fact {fact_id} added and approved", file=out)
    return 0


def _fact_list(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    statuses = tuple(FactStatus) if args.all else (FactStatus.APPROVED,)
    brain = _open(config)
    try:
        facts = brain.facts(statuses=statuses)
    finally:
        brain.close()
    for fact in facts:
        print(f"{fact.id:>4} {fact.status:8} {fact.scope}  {fact.statement}", file=out)
    if not facts:
        print("no facts", file=out)
    return 0


def _fact_approve(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    return _change_fact(config, out, args.id, approve=True)


def _fact_retire(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    return _change_fact(config, out, args.id, approve=False)


def _change_fact(config: AppConfig, out: TextIO, fact_id: int, *, approve: bool) -> int:
    brain = _open(config)
    try:
        with brain.run(CLI_SKILL, dry_run=False) as run:
            if approve:
                brain.approve_fact(run, fact_id)
            else:
                brain.retire_fact(run, fact_id)
    finally:
        brain.close()
    print(f"fact {fact_id} {'approved' if approve else 'retired'}", file=out)
    return 0


def _mirror(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        path = write_mirror(brain, config.paths.memory_mirror)
    finally:
        brain.close()
    print(f"memory mirror: {path}", file=out)
    return 0


def _recall(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    try:
        skill = load_skill(config.paths.skills_dir, args.skill, owner=brain.owner().display_name)
        result = recall(brain, skill, sender=args.sender)
    finally:
        brain.close()
    print(json.dumps(result.trace(), indent=2), file=out)
    for line in result.prompt_lines():
        print(line, file=out)
    return 0


def _skill_list(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    names = skill_names(config.paths.skills_dir)
    for name in names:
        print(name, file=out)
    if not names:
        print(f"no skills in {config.paths.skills_dir}", file=out)
    return 0


def _skill_check(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    names = args.names or skill_names(config.paths.skills_dir)
    if not names:
        print(f"no skills in {config.paths.skills_dir}", file=out)
        return 0
    failed = 0
    for name in names:
        try:
            skill = load_skill(config.paths.skills_dir, name)
        except SkillError as exc:
            failed += 1
            print(f"FAIL {name}: {exc}", file=out)
            continue
        print(
            f"ok   {name} v{skill.version}: {len(skill.steps)} steps, {len(skill.never)} NEVER "
            f"rules, {len(skill.examples)} examples, memory {list(skill.memory)}",
            file=out,
        )
    return 1 if failed else 0


def _model_check(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    brain = _open(config)
    backend = make_backend(config.model)
    try:
        traces = TraceWriter(config.paths.traces_dir)
        client = ModelClient(
            backend,
            max_retries=config.limits.max_retries,
            boundary_key=load_boundary_key(config.paths.boundary_key),
            brain=brain,
            traces=traces,
        )
        report = run_selfcheck(client, brain, think=args.think, trace_dir=config.paths.traces_dir)
        replies = [
            next((a.reply for a in reversed(r.decision.attempts) if a.reply), None)
            for r in report.results
        ]
        counter = backend if isinstance(backend, LlamaServerBackend) else None
        reasoning = [
            _reasoning_size(reply.thinking, counter) if reply is not None else None
            for reply in replies
        ]
    finally:
        brain.close()
    unit = "tokens" if counter is not None else "chars"
    info = report.info
    print(f"backend   {info.backend}", file=out)
    print(
        f"model     {info.model} ({info.detail}), {info.size_bytes / 1e9:.1f} GB on disk", file=out
    )
    if info.context is not None:
        print(f"context   {info.context} tokens on the server", file=out)
    print("local     yes, verified before any request", file=out)
    print(f"thinking  {'on' if report.think else 'off'}{_switch(backend, report.think)}", file=out)
    print("", file=out)
    for index, (result, reply, size) in enumerate(
        zip(report.results, replies, reasoning, strict=True), 1
    ):
        decision = result.decision
        label = (decision.output or {}).get("label", "-")
        speed = ""
        if reply is not None:
            speed = (
                f"  {decision.wall_ms / 1000:.2f}s, "
                f"prompt {reply.prompt_tokens_per_s or '-'} tok/s, "
                f"output {reply.generation_tokens_per_s or '-'} tok/s, "
                f"{reply.completion_tokens} output tokens, reasoning {size} {unit}"
            )
        print(
            f"probe {index}  {decision.status:11} {label:15} expected {result.expected:15} "
            f"failed checks {decision.failed_checks}{speed}",
            file=out,
        )
    valid = sum(1 for r in report.results if r.decision.status is DecisionStatus.OK)
    sizes = [size for size in reasoning if size]
    print("", file=out)
    print(f"schema-valid answers {valid}/{len(report.results)}", file=out)
    total = sum(sizes)
    print(f"reasoning {total} {unit} in total, {total // len(report.results)} per probe", file=out)
    if not report.think and sizes:
        print(
            f"warning: thinking was off, but the model reasoned anyway on {len(sizes)} of "
            f"{len(report.results)} probes. Its chat template may not honour the thinking "
            "switch: see thinking_control in hugo.toml.",
            file=out,
        )
    print(f"run {report.run_id}", file=out)
    print(f"trace {report.trace}", file=out)
    return 0 if report.all_valid else 1


def _switch(backend: object, think: bool) -> str:
    """What was actually sent to turn thinking on or off, for the report."""
    if isinstance(backend, LlamaServerBackend):
        sent = ", ".join(f"{k} = {v!r}" for k, v in backend.thinking_kwargs(think).items())
        return f" (sent {sent})"
    return f" (sent think = {str(think).lower()})"


def _reasoning_size(thinking: str, counter: LlamaServerBackend | None) -> int:
    if counter is None:
        return len(thinking)
    return counter.count_tokens(thinking)


def _mail(config: AppConfig, *, live: bool) -> MailClient:
    return mail_client(config, live=live)


def _mail_received(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    now = system_clock()
    zone = config.runtime.zone
    try:
        day = date.fromisoformat(args.day) if args.day else now.astimezone(zone).date()
    except ValueError:
        raise MailError(f"{args.day!r} is not a day as YYYY-MM-DD") from None
    mail = _mail(config, live=False)
    try:
        received = read_day(mail, day, zone, now=now)
    finally:
        mail.close()
    save_day(config.paths.data_dir, day, received)
    spam = sum(1 for m in received.emails if m.in_spam)
    print(f"{day}: {len(received.emails) - spam} in the inbox, {spam} in the spam folder", file=out)
    return 0


def _mail_folders(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    mail = _mail(config, live=False)
    try:
        folders = mail.folders()
        boxes = mail.mailboxes()
        can_move = mail.can_move
    finally:
        mail.close()
    for folder in folders:
        flags = " ".join(folder.flags)
        print(f"{folder.name:30} {flags}", file=out)
    print("", file=out)
    print(f"inbox   {boxes.inbox.name}", file=out)
    junk = f"{boxes.junk.name} (found by {boxes.junk_found_by})" if boxes.junk else "none found"
    print(f"spam    {junk}", file=out)
    print(f"sent    {boxes.sent.name if boxes.sent else 'none found'}", file=out)
    archive = (
        f"{boxes.archive.name} (found by {boxes.archive_found_by})"
        if boxes.archive
        else "none found"
    )
    print(f"archive {archive}", file=out)
    print(f"MOVE    {'offered' if can_move else 'not offered, so live runs cannot move'}", file=out)
    return 0


def _mail_export(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    if args.eval_set == TEST_SET:
        return _mail_export_test(args, config, out)
    if args.add:
        return _mail_export_add(args, config, out)
    if args.inbox < 0 or args.spam < 0:
        raise ExportError("--inbox and --spam must be 0 or more")
    brain = _open(config)
    mail = _mail(config, live=False)
    try:
        result = export_for_labelling(
            brain,
            mail,
            config.paths.eval_dir,
            inbox_count=args.inbox,
            spam_count=args.spam,
            history_days=config.triage.history_days,
            force=args.force,
        )
    finally:
        mail.close()
        brain.close()
    print(f"exported {result.inbox} inbox and {result.spam} spam emails", file=out)
    print(f"label them in {result.csv_path}", file=out)
    print(f"model inputs  {result.inputs_path}", file=out)
    if result.backup is not None:
        print(f"the previous export is kept at {result.backup}", file=out)
    print(label_help(), file=out)
    return 0


def _mail_export_test(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    if args.add:
        raise ExportError("--add picks older mail, so it is for the dev set only")
    brain = _open(config)
    mail = _mail(config, live=False)
    try:
        result = export_held_out(
            brain,
            mail,
            config.paths.eval_set_dir(DEV_SET),
            config.paths.eval_set_dir(TEST_SET),
            inbox_count=args.inbox,
            spam_count=args.spam,
            minimum=args.min,
            history_days=config.triage.history_days,
            force=args.force,
        )
    finally:
        mail.close()
        brain.close()
    print(
        f"exported {result.inbox} inbox and {result.spam} spam emails that arrived after the dev "
        "and test sets, for the held-out test set",
        file=out,
    )
    print(f"label them in {result.csv_path}", file=out)
    print(f"model inputs  {result.inputs_path}", file=out)
    if result.backup is not None:
        print(f"the previous export is kept at {result.backup}", file=out)
    print(label_help(), file=out)
    return 0


def _mail_export_add(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    quotas = Quotas(
        sent_contact=args.from_sent,
        first_contact=args.first_contact,
        archive=args.archive,
        older_inbox=args.older_inbox,
        scan=args.scan,
    )
    quotas.check()
    brain = _open(config)
    mail = _mail(config, live=False)
    try:
        result = add_to_export(
            brain,
            mail,
            config.paths.eval_dir,
            quotas=quotas,
            history_days=config.triage.history_days,
            held_out_dir=config.paths.eval_set_dir(TEST_SET),
        )
    finally:
        mail.close()
        brain.close()
    for source, count in result.added.items():
        print(f"added {count:3} of {result.wanted[source]:3}  {source}", file=out)
    print(f"skipped {result.skipped_known} already in the set", file=out)
    for note in result.notes:
        print(f"note: {note}", file=out)
    if result.backups is not None:
        print(f"backups kept at {result.backups[0]} and {result.backups[1]}", file=out)
    print(f"label the new rows in {result.csv_path}", file=out)
    print(label_help(), file=out)
    return 0


def _progress_line(event: Progress) -> str:
    """One line for a triage progress event. Never a snippet: only who, what, and where."""
    if isinstance(event, ReadingFolder):
        kind = "spam folder" if event.in_spam else "inbox"
        return f"reading {kind} {event.folder}: {_count(event.emails, 'email')}"
    if isinstance(event, LookingUpSenders):
        lookups = event.senders - event.cached
        return (
            f"sender history: {_count(event.senders, 'sender')}, {event.cached} from the cache, "
            f"{lookups} to look up"
        )
    where = "spam " if event.in_spam else "inbox"
    outcome = event.label or event.status
    target = event.planned_folder or "stays"
    if event.moved:
        target = f"moved to {event.planned_folder}"
    elif event.planned_folder:
        target = f"would go to {event.planned_folder}"
    subject = event.subject if len(event.subject) <= 50 else event.subject[:47] + "..."
    return (
        f"{where} {outcome:15} {event.decided_by:5} {event.seconds:5.1f}s  {target:32} "
        f"{event.sender[:30]:30} {subject}"
    )


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _triage(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    if args.live and not config.triage.allow_moves:
        raise MailPolicyError("live runs are off: set allow_moves = true in hugo.toml first")
    inbox_limit = args.limit if args.limit is not None else config.triage.inbox_limit
    spam_limit = args.spam_limit if args.spam_limit is not None else config.triage.spam_limit
    if inbox_limit < 1 or spam_limit < 0:
        raise MailPolicyError("--limit must be at least 1 and --spam-limit at least 0")
    brain = _open(config)
    try:
        skill = load_skill(config.paths.skills_dir, SKILL_NAME, owner=brain.owner().display_name)
        model = model_client(config, brain)
        model.verify_local()
        mail = _mail(config, live=args.live)
        try:
            if args.live and not mail.can_move:
                raise MailPolicyError("the server does not offer MOVE, so Hugo moves nothing")
            report = run_triage(
                brain,
                model,
                mail,
                skill,
                inbox_limit=inbox_limit,
                spam_limit=spam_limit,
                history_days=config.triage.history_days,
                live=args.live,
                progress=lambda event: print(_progress_line(event), file=out, flush=True),
            )
        finally:
            mail.close()
    finally:
        brain.close()
    print("", file=out)
    if report.corrections is not None:
        print(f"corrections: {report.corrections.summary()}", file=out)
        for lesson_id in report.corrections.lessons:
            print(f"  new candidate lesson {lesson_id}", file=out)
    print(report.summary(), file=out)
    print(f"run {report.run_id}", file=out)
    print(f"trace {config.paths.traces_dir / (report.run_id + '.jsonl')}", file=out)
    return 0
