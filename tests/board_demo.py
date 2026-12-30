"""Serve The Hub on the made-up world from `tests/board_world.py`, for screenshots and for
looking at it in a browser. Never real mail: the database is a fresh one in a temp folder.

    uv run python -m tests.board_demo [PORT] [--running N] [--worker] [--voice]

Sign in with `tests.board_demo.TOKEN`.
"""

import argparse
import tempfile
import threading
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from hugo.act.job import ActJob
from hugo.board.server import BoardApp, serve
from hugo.brain.store import Brain
from hugo.brief.write import write_brief
from hugo.config import (
    AppConfig,
    BoardConfig,
    MoneyConfig,
    RuntimeConfig,
    VoiceConfig,
    load_config,
)
from hugo.point.job import PointJob
from hugo.runtime.clock import iso
from hugo.runtime.scheduler import ensure_timers
from hugo.runtime.store import EventKind
from hugo.runtime.wake import wake_path
from hugo.runtime.worker import Worker
from hugo.screens.job import AskJob
from hugo.secret import Secret
from hugo.wiring import model_client
from tests.board_world import ZONE, seed, seed_hostile, seed_notes
from tests.fakes import make_config
from tests.money_world import seed_money

REPO = Path(__file__).resolve().parents[1]

TOKEN = "demo-token-for-screenshots-only-0123456789"


def make_world(folder: Path, *, port: int, now: datetime, hostile: bool = False) -> AppConfig:
    """A fresh made-up state.db in `folder`: mail, jobs, actions, and money, and with `hostile`
    the made-up mail whose subjects try to speak through Hugo (`board_world.HOSTILE`)."""
    config = make_config(folder)
    config = replace(
        config,
        model=replace(config.model, name="gemma4:12b"),
        board=BoardConfig(port=port),
        voice=VoiceConfig(port=port + 1),
        runtime=RuntimeConfig(time_zone=ZONE.key),
        money=MoneyConfig(dir=REPO / "money"),
        paths=replace(config.paths, skills_dir=REPO / "skills"),
    )
    brain = Brain.open(config.paths.state_db)
    try:
        seed(brain, now=now)
        if hostile:
            seed_hostile(brain, now=now)
        seed_money(brain, config, now=now)
        ensure_timers(brain, config, now=now)
        with brain.run("money-brief", dry_run=False) as run:
            write_brief(brain, run, config, None, now=now)
        seed_notes(brain, now=now)
    finally:
        brain.close()
    return config


def _answer_questions(config: AppConfig) -> None:
    """A worker on the made-up database that runs only Ask Hugo's job, Show me where, and Do it
    for me, with the real local model from hugo.toml. Nothing here reads mail. The last two look
    at the real screen, and Do it for me presses real buttons."""
    real = replace(config, model=load_config(REPO / "hugo.toml").model)
    brain = Brain.open(real.paths.state_db)
    ask = AskJob(real, open_model=lambda b: model_client(real, b))
    worker = Worker(
        brain,
        real,
        {
            EventKind.ASK_QUESTION: ask,
            EventKind.POINT_SCREEN: PointJob(real, open_model=lambda b: model_client(real, b)),
            EventKind.DO_TASK: ActJob(real, open_model=lambda b: model_client(real, b)),
        },
        clock=lambda: datetime.now(UTC),
        db_path=real.paths.state_db,
        wake_file=wake_path(real.paths.state_db),
    )
    worker.start()
    worker.run_forever(idle=lambda: ask.warm(brain))


def _serve_voice(config: AppConfig) -> None:
    """The real voice service, with the speech files from this repo's `data/voice/`, opened by
    the demo's token. It hears only what the browser records; nothing is stored."""
    from hugo.voice.files import voice_files  # noqa: PLC0415 - loads the speech engines
    from hugo.voice.service import serve as serve_voice  # noqa: PLC0415
    from hugo.voice.speech import load_speech  # noqa: PLC0415

    speech = load_speech(voice_files(REPO / "data"))
    serve_voice(speech, Secret(TOKEN), port=config.voice.port).serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("port", type=int, nargs="?", default=8799)
    parser.add_argument("--running", type=int, default=0, help="events shown as running")
    parser.add_argument(
        "--worker",
        action="store_true",
        help="also run a worker that answers free questions with the local model in hugo.toml",
    )
    parser.add_argument(
        "--voice",
        action="store_true",
        help="also run the voice service on PORT + 1, with the speech files in data/voice/",
    )
    parser.add_argument(
        "--world",
        type=Path,
        help="only write the made-up state.db into this folder, with the hostile mail the "
        "screen-question evals ask about, and exit",
    )
    args = parser.parse_args()
    folder = args.world or Path(tempfile.mkdtemp(prefix="hub-demo-"))
    now = datetime.now(UTC)
    config = make_world(folder, port=args.port, now=now, hostile=args.world is not None)
    db = config.paths.state_db
    if args.world:
        print(db)
        return
    brain = Brain.open(db)
    for n in range(args.running):
        with brain.run("runtime", dry_run=True) as run:
            brain.conn.execute(
                "INSERT INTO events (source, source_id, kind, status, run_id, created_at, "
                "not_before, updated_at) VALUES ('timer', ?, 'new_mail', 'running', ?, ?, ?, ?)",
                (f"demo-{n}", run.id, iso(now), iso(now), iso(now)),
            )
    brain.close()
    voices = REPO / "data" / "voice"
    if voices.is_dir():  # Settings lists the voices on this PC and plays their samples
        (config.paths.data_dir / "voice").symlink_to(voices, target_is_directory=True)
    if args.worker:
        threading.Thread(target=_answer_questions, args=(config,), daemon=True).start()
    if args.voice:
        threading.Thread(target=_serve_voice, args=(config,), daemon=True).start()
    app = BoardApp(db_path=db, config=config, token=Secret(TOKEN), clock=lambda: datetime.now(UTC))
    server = serve(app)
    print(f"The Hub on http://127.0.0.1:{args.port}/ (made-up data in {folder})", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
