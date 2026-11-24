"""Command-line entry point: run a subagent, run model evals, or sign in to Gmail."""

import argparse
import signal
import sys
from collections.abc import Sequence
from pathlib import Path

from back_office.admin.launch import add_admin_parser, run_admin
from back_office.brief import BriefError, load_brief
from back_office.config import ConfigError, load_config
from back_office.evals.cases import CaseError, Suite, load_all
from back_office.evals.events import EventsError, load_events
from back_office.evals.regrade import read_regrades, regrade, status_counts, write_regrades
from back_office.evals.report import render
from back_office.evals.results import ResultsError, read_results
from back_office.evals.runner import RunAbortedError, load_candidates, run_eval
from back_office.gmail import commands as gmail
from back_office.logs import JsonlLogger
from back_office.runner import run_brief
from back_office.tools.registry import ToolRegistrationError

EXIT_OK = 0
EXIT_TASK_FAILED = 1
EXIT_USAGE = 2
EXIT_INTERRUPTED = 130

DEFAULT_CONFIG = Path("back-office.toml")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="back-office", description="Back office agent system.")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run one subagent on a brief file")
    run.add_argument("brief", type=Path, help="path to a brief TOML file")
    evals = commands.add_parser("eval", help="run model evals and render the report")
    eval_commands = evals.add_subparsers(dest="eval_command", required=True)
    eval_run = eval_commands.add_parser(
        "run", help="run every case N times per candidate model; resumes an interrupted run"
    )
    _config_option(eval_run)
    eval_run.add_argument(
        "--candidates",
        type=Path,
        default=Path("evals/candidates.toml"),
        help="candidate models (default: evals/candidates.toml)",
    )
    eval_run.add_argument("--cases", type=Path, default=Path("evals/cases"), help="case directory")
    eval_run.add_argument(
        "--results",
        type=Path,
        default=Path("evals/results.jsonl"),
        help="results file to append to (default: evals/results.jsonl)",
    )
    eval_run.add_argument("--runs", type=int, default=5, help="runs per case (default: 5)")
    eval_run.add_argument(
        "--model",
        action="append",
        default=[],
        help="only this candidate; repeat for several (default: all candidates)",
    )
    eval_run.add_argument(
        "--suite",
        action="append",
        default=[],
        choices=[s.value for s in Suite],
        help="only this suite; repeat for several (default: all suites)",
    )
    fence = eval_run.add_mutually_exclusive_group()
    fence.add_argument(
        "--accept-code-fence",
        action="store_true",
        help="accept an answer wrapped in one Markdown code fence; this is now the default, "
        "because the subagent loop accepts it, and the flag is kept for old command lines",
    )
    fence.add_argument(
        "--strict-output",
        action="store_true",
        help="accept only a bare JSON object, as the subagent loop used to; use a separate "
        "results file, since it changes what is measured",
    )
    eval_report = eval_commands.add_parser("report", help="render a Markdown report")
    eval_report.add_argument("results", type=Path, help="results file")
    eval_report.add_argument(
        "--notes", type=Path, help="Markdown to put at the top, such as the recommendation"
    )
    eval_report.add_argument(
        "--events",
        type=Path,
        help="TOML file of known disturbances during the run, to flag overlapping attempts",
    )
    eval_report.add_argument(
        "--compare",
        nargs=2,
        action="append",
        default=[],
        metavar=("A", "B"),
        help="also pair these two models (repeatable); the top two are always paired",
    )
    eval_report.add_argument(
        "--regrade",
        type=Path,
        help="a file made by `eval regrade`: adds a table of recorded and regraded verdicts",
    )
    eval_report.add_argument(
        "--output", type=Path, help="write the report here instead of standard output"
    )
    eval_regrade = eval_commands.add_parser(
        "regrade",
        help="grade saved summary answers again with the current grader, calling no model",
    )
    eval_regrade.add_argument("results", type=Path, help="results file; it is not changed")
    eval_regrade.add_argument(
        "--cases", type=Path, default=Path("evals/cases"), help="case directory"
    )
    eval_regrade.add_argument(
        "--output", type=Path, required=True, help="new regrade file; must not exist"
    )
    gmail_login = commands.add_parser("gmail-login", help="sign in one Gmail account, read-only")
    gmail_login.add_argument(
        "--account", required=True, help="a short label you pick for the mailbox, e.g. personal"
    )
    gmail_status = commands.add_parser("gmail-status", help="show every Gmail sign-in")
    gmail_labels = commands.add_parser(
        "gmail-labels", help="list one Gmail account's label ids and names, read-only"
    )
    gmail_labels.add_argument(
        "--account", required=True, help="the account's label, as given to gmail-login"
    )
    for command in (run, gmail_login, gmail_status, gmail_labels):
        _config_option(command)
    add_admin_parser(commands)
    return parser


def _config_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG,
        help="path to the config file (default: ./back-office.toml)",
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command in {"gmail-login", "gmail-status", "gmail-labels"}:
        return _gmail(args)
    if args.command == "admin":
        return run_admin(args)
    if args.command == "eval":
        return _eval_main(args)
    try:
        config = load_config(args.config)
        brief = load_brief(args.brief)
        record, result = run_brief(brief, config)
    except (ConfigError, BriefError, ToolRegistrationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    print(f"task: {record.id}")
    print(f"status: {'done' if result.ok else 'failed'}")
    print(f"summary: {result.summary}")
    print(f"result: {record.result_path}")
    return EXIT_OK if result.ok else EXIT_TASK_FAILED


def _gmail(args: argparse.Namespace) -> int:
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    env = gmail.Env(logger=JsonlLogger(config.paths.log_path))
    if args.command == "gmail-login":
        return gmail.login(config.gmail, args.account, env)
    if args.command == "gmail-labels":
        return gmail.labels(config.gmail, args.account, env)
    return gmail.status(config.gmail, env)


def _eval_main(args: argparse.Namespace) -> int:
    try:
        if args.eval_command == "report":
            return _eval_report(args)
        if args.eval_command == "regrade":
            return _eval_regrade(args)
        return _eval_run(args)
    except (ConfigError, CaseError, ResultsError, EventsError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except RunAbortedError as exc:
        print(f"aborted: {exc}", file=sys.stderr)
        return EXIT_TASK_FAILED
    except KeyboardInterrupt:
        print("interrupted: rerun the same command to resume", file=sys.stderr)
        return EXIT_INTERRUPTED


def _eval_run(args: argparse.Namespace) -> int:
    if args.runs < 1:
        raise ConfigError("--runs must be at least 1")
    config = load_config(args.config)
    candidates = load_candidates(args.candidates, config.model)
    if args.model:
        unknown = sorted(set(args.model) - {c.name for c in candidates})
        if unknown:
            raise ConfigError(f"not in {args.candidates}: {unknown}")
        candidates = tuple(c for c in candidates if c.name in args.model)
    suites = tuple(Suite(s) for s in args.suite) or tuple(Suite)
    # A terminated run unwinds like Ctrl-C, so the runner still unloads the model.
    signal.signal(signal.SIGTERM, _interrupt)
    run_eval(
        candidates,
        load_all(args.cases, suites),
        runs=args.runs,
        results_path=args.results,
        max_retries=config.limits.max_retries,
        accept_code_fence=not args.strict_output,
        progress=lambda line: print(line, flush=True),
    )
    print(f"results: {args.results}")
    return EXIT_OK


def _interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


def _eval_regrade(args: argparse.Namespace) -> int:
    records = read_results(args.results)
    if not records:
        raise ResultsError(f"no results in {args.results}")
    regrades = regrade(records, load_all(args.cases, (Suite.GROUNDED_SUMMARY,)))
    write_regrades(args.output, regrades)
    for status, count in sorted(status_counts(regrades).items()):
        print(f"{status}: {count}")
    print(f"regrade: {args.output}")
    return EXIT_OK


def _eval_report(args: argparse.Namespace) -> int:
    records = read_results(args.results)
    if not records:
        raise ResultsError(f"no results in {args.results}")
    notes = ""
    if args.notes:
        try:
            notes = args.notes.read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigError(f"cannot read notes {args.notes}: {exc}") from exc
    events = load_events(args.events) if args.events else ()
    try:
        report = render(
            records,
            source_name=args.results.name,
            notes=notes,
            events=events,
            compare=[(a, b) for a, b in args.compare],
            regrades=read_regrades(args.regrade) if args.regrade else (),
        )
    except ValueError as exc:
        raise ResultsError(str(exc)) from exc
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report, encoding="utf-8")
        print(f"report: {args.output}")
    else:
        print(report, end="")
    return EXIT_OK
