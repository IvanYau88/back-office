"""Command-line entry point: run one minion on a brief file."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from back_office.admin.launch import add_admin_parser, run_admin
from back_office.brief import BriefError, load_brief
from back_office.config import ConfigError, load_config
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
    run.add_argument(
        "--config",
        type=Path,
        default=Path("back-office.toml"),
        help="path to the config file (default: ./back-office.toml)",
    )
    add_admin_parser(commands)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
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
