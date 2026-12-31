"""`hugo board serve` and `hugo board token`."""

import argparse
import os
import signal
import tempfile
from pathlib import Path
from typing import Any, NoReturn, TextIO

from hugo.board.server import BoardApp, check_token, new_token, serve
from hugo.brain.mirror import mirror_after_runs
from hugo.careerops.client import career_chat
from hugo.config import AppConfig
from hugo.runtime.clock import system_clock
from hugo.secret import Secret
from hugo.wiring import BOARD_TOKEN, board_token


def add_board_commands(groups: Any) -> None:
    board = groups.add_parser("board", help="the private board, a local web page").add_subparsers(
        dest="action", required=True
    )
    board.add_parser("serve", help="serve the board on [board] listen and port").set_defaults(
        handler=_serve
    )
    token = board.add_parser("token", help="whether .env has a board token, or make one")
    token.add_argument("--new", action="store_true", help="write a new random token to .env")
    token.add_argument("--show", action="store_true", help="print the new token once")
    token.set_defaults(handler=_token)


def _terminate(signum: int, frame: object) -> NoReturn:
    raise SystemExit(128 + signum)


def _serve(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    signal.signal(signal.SIGTERM, _terminate)
    token = check_token(board_token(config))
    app = BoardApp(
        db_path=config.paths.state_db,
        config=config,
        token=token,
        clock=system_clock,
        after_run=mirror_after_runs(config.paths.memory_mirror),
        careerops=career_chat(config.paths.env_file, config.paths.data_dir) is not None,
    )
    with app.brain():
        pass  # opens state.db once now: a schema update or a refusal shows before serving
    server = serve(app)
    where = f"http://{config.board.listen}:{config.board.port}/"
    print(f"board on {where} (sign in with HUGO_BOARD_TOKEN)", file=out, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _token(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    if not args.new:
        found = board_token(config)
        print("the board token is set in .env" if found else "no board token in .env", file=out)
        return 0 if found else 1
    token = new_token()
    write_env_value(config.paths.env_file, BOARD_TOKEN, Secret(token))
    print(f"wrote a new {BOARD_TOKEN} to {config.paths.env_file}", file=out)
    if args.show:
        print(token, file=out)
    return 0


def write_env_value(path: Path, key: str, value: Secret) -> None:
    """Set `key` in `.env`, replacing an old line, keeping every other line and mode 600."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    kept = [line for line in lines if line.partition("=")[0].strip() != key]
    kept.append(f"{key}={value.reveal()}")
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".env.")
    try:
        os.fchmod(handle, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write("\n".join(kept) + "\n")
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
