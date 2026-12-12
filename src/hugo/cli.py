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
from pathlib import Path
from typing import TextIO

from hugo.brain.db import BrainError
from hugo.brain.mirror import mirror_after_runs, write_mirror
from hugo.brain.retrieval import recall
from hugo.brain.scopes import ScopeError
from hugo.brain.store import Brain, FactStatus, LessonStatus
from hugo.config import AppConfig, ConfigError, load_config
from hugo.model.backends import make_backend
from hugo.model.client import DecisionStatus, ModelClient
from hugo.model.http import ModelError
from hugo.model.selfcheck import run_selfcheck
from hugo.model.trace import TraceWriter
from hugo.skills.loader import SkillError, load_skill, skill_names

DEFAULT_CONFIG = Path("hugo.toml")
CLI_SKILL = "cli"

type Command = Callable[[argparse.Namespace, AppConfig, TextIO], int]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hugo", description="Hugo, a personal life-admin agent.")
    parser.add_argument(
        "--config", type=Path, default=DEFAULT_CONFIG, help="config file (default: ./hugo.toml)"
    )
    groups = parser.add_subparsers(dest="group", required=True)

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

    lesson = groups.add_parser("lesson", help="lessons Hugo has learned").add_subparsers(
        dest="action", required=True
    )
    lessons = lesson.add_parser("list", help="lessons, with provenance and fired counts")
    lessons.add_argument(
        "--status", choices=[*LessonStatus, "all"], default="all", help="default: all"
    )
    lessons.set_defaults(handler=_lesson_list)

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

    skill = groups.add_parser("skill", help="skill files").add_subparsers(
        dest="action", required=True
    )
    skill.add_parser("list", help="skill files by name").set_defaults(handler=_skill_list)
    check = skill.add_parser("check", help="check skill files against the format")
    check.add_argument("names", nargs="*", help="default: every skill")
    check.set_defaults(handler=_skill_check)
    return parser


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
    except (BrainError, ScopeError, SkillError, ModelError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1


def _open(config: AppConfig) -> Brain:
    return Brain.open(
        config.paths.state_db, after_run=mirror_after_runs(config.paths.memory_mirror)
    )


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


def _lesson_list(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    statuses = tuple(LessonStatus) if args.status == "all" else (LessonStatus(args.status),)
    brain = _open(config)
    try:
        lessons = brain.lessons(statuses=statuses)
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
    if not lessons:
        print("no lessons", file=out)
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
    skill = load_skill(config.paths.skills_dir, args.skill)
    brain = _open(config)
    try:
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
    try:
        traces = TraceWriter(config.paths.traces_dir)
        client = ModelClient(
            make_backend(config.model),
            max_retries=config.limits.max_retries,
            brain=brain,
            traces=traces,
        )
        report = run_selfcheck(client, brain, think=args.think, trace_dir=config.paths.traces_dir)
    finally:
        brain.close()
    info = report.info
    print(f"backend   {info.backend}", file=out)
    print(
        f"model     {info.model} ({info.detail}), {info.size_bytes / 1e9:.1f} GB on disk", file=out
    )
    if info.context is not None:
        print(f"context   {info.context} tokens on the server", file=out)
    print("local     yes, verified before any request", file=out)
    print(f"thinking  {'on' if report.think else 'off'}", file=out)
    print("", file=out)
    for index, result in enumerate(report.results, 1):
        decision = result.decision
        label = (decision.output or {}).get("label", "-")
        last = next((a.reply for a in reversed(decision.attempts) if a.reply), None)
        speed = ""
        if last is not None:
            speed = (
                f"  {decision.wall_ms / 1000:.2f}s, "
                f"prompt {last.prompt_tokens_per_s or '-'} tok/s, "
                f"output {last.generation_tokens_per_s or '-'} tok/s"
            )
        print(
            f"probe {index}  {decision.status:11} {label:15} expected {result.expected:15} "
            f"failed checks {decision.failed_checks}{speed}",
            file=out,
        )
    valid = sum(1 for r in report.results if r.decision.status is DecisionStatus.OK)
    print("", file=out)
    print(f"schema-valid answers {valid}/{len(report.results)}", file=out)
    print(f"run {report.run_id}", file=out)
    print(f"trace {report.trace}", file=out)
    return 0 if report.all_valid else 1
