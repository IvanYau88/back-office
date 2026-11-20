"""The `back-office admin` command: build the service, bind to loopback, serve until stopped.

This module and the rest of `back_office.admin` must not import the model adapter.
"""

import argparse
import signal
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import FrameType
from typing import Any

from back_office.admin.decisions import DecisionStore
from back_office.admin.demo import DEMO_LEAD_NAME, DEMO_LIMITS, DEMO_MODEL, build_demo
from back_office.admin.server import DEFAULT_PORT, AdminServer, BindAddressError
from back_office.admin.service import AdminService
from back_office.config import ConfigError, load_config

EXIT_OK = 0
EXIT_USAGE = 2
DEFAULT_CONFIG = Path("back-office.toml")
DECISIONS_FILE = Path("data") / "decisions.jsonl"


class AdminUsageError(Exception):
    """The command line asks for something the admin page refuses to do."""


def add_admin_parser(commands: Any) -> None:
    admin = commands.add_parser(
        "admin",
        help="serve the local admin page (127.0.0.1 only, never calls the model)",
    )
    admin.add_argument(
        "--config",
        type=Path,
        default=None,
        help="path to the config file (default: ./back-office.toml)",
    )
    admin.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help=f"port (default: {DEFAULT_PORT})"
    )
    admin.add_argument(
        "--demo",
        action="store_true",
        help="show made-up sample data from a temporary folder (touches nothing real)",
    )


@contextmanager
def admin_server(args: argparse.Namespace) -> Iterator[tuple[AdminServer, list[str]]]:
    """A bound server and the lines to tell the user. Demo files are removed on exit."""
    if args.demo:
        if args.config is not None:
            raise AdminUsageError("--demo cannot be combined with --config")
        with tempfile.TemporaryDirectory(prefix="back-office-demo-") as folder:
            paths = build_demo(Path(folder))
            service = AdminService(
                state_dir=paths.state_dir,
                log_path=paths.log_path,
                limits=DEMO_LIMITS,
                decisions=DecisionStore(paths.decisions_path),
                lead_name=DEMO_LEAD_NAME,
                subagent_model=DEMO_MODEL,
                chat_path=paths.chat_path,
                demo=True,
            )
            notes = ["demo mode: sample data in a temporary folder, removed on exit"]
            yield from _serve(service, args.port, notes)
        return
    config_path = args.config or DEFAULT_CONFIG
    config = load_config(config_path)
    decisions = config_path.resolve().parent / DECISIONS_FILE
    service = AdminService(
        state_dir=config.paths.state_dir,
        log_path=config.paths.log_path,
        limits=config.limits,
        decisions=DecisionStore(decisions),
        lead_name=config.lead.display_name,
        subagent_model=config.model.name,
        lead_model=None,  # the config has no lead model until the lead stage adds one
        chat_path=None,  # the lead does not exist yet, so there is no conversation to read
    )
    yield from _serve(service, args.port, [f"decisions are recorded in {decisions}"])


def _serve(
    service: AdminService, port: int, notes: list[str]
) -> Iterator[tuple[AdminServer, list[str]]]:
    server = AdminServer(service, port=port)
    try:
        yield server, [f"admin page: http://127.0.0.1:{server.port}/", *notes]
    finally:
        server.server_close()


def _stop_like_ctrl_c(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def run_admin(args: argparse.Namespace) -> int:
    # A plain `kill` or supervisor stop (SIGTERM) and a closed terminal (SIGHUP, which
    # Windows does not have) must unwind like Ctrl-C, so the server closes and the
    # demo's temporary folder is removed.
    stop_signals = [signal.SIGTERM, *([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])]
    previous = {signum: signal.signal(signum, _stop_like_ctrl_c) for signum in stop_signals}
    try:
        return _run_admin(args)
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _run_admin(args: argparse.Namespace) -> int:
    try:
        with admin_server(args) as (server, lines):
            try:
                print("\n".join(lines), flush=True)
                server.serve_forever()
            except KeyboardInterrupt:
                # The controlling terminal may already be gone after SIGHUP.
                pass
    except (AdminUsageError, ConfigError, BindAddressError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    return EXIT_OK
