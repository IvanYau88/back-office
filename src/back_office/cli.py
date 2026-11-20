"""Command-line entry point: run one subagent on a brief file, or sign in to Gmail."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from back_office.admin.launch import add_admin_parser, run_admin
from back_office.brief import BriefError, load_brief
from back_office.config import ConfigError, load_config
from back_office.gmail import commands as gmail
from back_office.logs import JsonlLogger
from back_office.runner import run_brief
from back_office.tools.registry import ToolRegistrationError

EXIT_OK = 0
EXIT_TASK_FAILED = 1
EXIT_USAGE = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="back-office", description="Back office agent system.")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run one minion on a brief file")
    run.add_argument("brief", type=Path, help="path to a brief TOML file")
    gmail_login = commands.add_parser("gmail-login", help="sign in one Gmail account, read-only")
    gmail_login.add_argument(
        "--account", required=True, help="a short label you pick for the mailbox, e.g. personal"
    )
    gmail_status = commands.add_parser("gmail-status", help="show every Gmail sign-in")
    for command in (run, gmail_login, gmail_status):
        command.add_argument(
            "--config",
            type=Path,
            default=Path("back-office.toml"),
            help="path to the config file (default: ./back-office.toml)",
        )
    add_admin_parser(commands)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command in {"gmail-login", "gmail-status"}:
        return _gmail(args)
    if args.command == "admin":
        return run_admin(args)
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
    return gmail.status(config.gmail, env)
