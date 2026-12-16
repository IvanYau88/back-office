"""Serve The Hub on the made-up world from `tests/board_world.py`, for screenshots and for
looking at it in a browser. Never real mail: the database is a fresh one in a temp folder.

    uv run python -m tests.board_demo [PORT] [--running N]

Sign in with `tests.board_demo.TOKEN`.
"""

import argparse
import tempfile
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from hugo.board.server import BoardApp, serve
from hugo.brain.store import Brain
from hugo.config import BoardConfig, RuntimeConfig
from hugo.runtime.clock import iso
from hugo.runtime.scheduler import ensure_timers
from hugo.secret import Secret
from tests.board_world import ZONE, seed
from tests.fakes import make_config

TOKEN = "demo-token-for-screenshots-only-0123456789"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("port", type=int, nargs="?", default=8799)
    parser.add_argument("--running", type=int, default=0, help="events shown as running")
    args = parser.parse_args()
    folder = Path(tempfile.mkdtemp(prefix="hub-demo-"))
    config = make_config(folder)
    config = replace(
        config,
        model=replace(config.model, name="gemma4:12b"),
        board=BoardConfig(port=args.port),
        runtime=RuntimeConfig(time_zone=ZONE.key),
    )
    now = datetime.now(UTC)
    db = folder / "state.db"
    brain = Brain.open(db)
    seed(brain, now=now)
    ensure_timers(brain, config, now=now)
    for n in range(args.running):
        with brain.run("runtime", dry_run=True) as run:
            brain.conn.execute(
                "INSERT INTO events (source, source_id, kind, status, run_id, created_at, "
                "not_before, updated_at) VALUES ('timer', ?, 'new_mail', 'running', ?, ?, ?, ?)",
                (f"demo-{n}", run.id, iso(now), iso(now), iso(now)),
            )
    brain.close()
    app = BoardApp(db_path=db, config=config, token=Secret(TOKEN), clock=lambda: datetime.now(UTC))
    server = serve(app)
    print(f"The Hub on http://127.0.0.1:{args.port}/ (made-up data in {folder})", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
