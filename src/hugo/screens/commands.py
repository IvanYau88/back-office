"""`hugo screens`: measure the screen planner on a written question set."""

import argparse
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from hugo.brain.store import Brain
from hugo.config import AppConfig
from hugo.runtime.clock import system_clock
from hugo.screens.answer import Skills
from hugo.screens.evals import (
    Result,
    ScreenEvalError,
    load_answers,
    load_questions,
    run_eval,
    totals_lines,
    write_report,
)
from hugo.screens.planner import PLAN_SKILL, REPLY_SKILL
from hugo.screens.tools import Where
from hugo.skills.loader import load_skill
from hugo.voice.files import voice_files
from hugo.voice.speech import load_speech
from hugo.wiring import model_client

QUESTIONS = Path(__file__).resolve().parents[3] / "evals" / "screen-questions"
SETS = ("dev", "test")


def add_screens_commands(groups: Any) -> None:
    screens = groups.add_parser("screens", help="Ask Hugo's screen plans").add_subparsers(
        dest="screens_command", required=True
    )
    run = screens.add_parser("eval", help="measure the planner on a question set")
    run.add_argument("--set", choices=SETS, default="dev", help="dev to tune on, test held out")
    run.add_argument("--think", choices=("off", "on", "both"), default="off")
    run.add_argument(
        "--db",
        type=Path,
        required=True,
        help="a throwaway copy of a made-up state.db: the tools run on it and it gets the runs",
    )
    run.add_argument("--only", nargs="*", help="question ids to run, for a quick look")
    run.add_argument(
        "--spoken",
        action="store_true",
        help="Piper reads each question aloud and Whisper transcribes it first, as on a call",
    )
    run.set_defaults(handler=_eval)


def _eval(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    if args.db.resolve() == config.paths.state_db.resolve():
        raise ScreenEvalError("give the eval a throwaway copy, never the real state.db")
    if not args.db.exists():
        raise ScreenEvalError(f"{args.db} does not exist")
    questions = load_questions(QUESTIONS / f"{args.set}.json")
    if args.only:
        questions = [q for q in questions if q.id in set(args.only)]
    brain = Brain.open(args.db)
    try:
        model = model_client(config, brain)
        skills = Skills(
            plan=load_skill(config.paths.skills_dir, PLAN_SKILL),
            reply=load_skill(config.paths.skills_dir, REPLY_SKILL),
        )
        where = Where(config.runtime.zone, system_clock(), config.jobs.quiet_days)
        hear = _hearing(config) if args.spoken else None
        thinks = {"off": [False], "on": [True], "both": [False, True]}[args.think]
        for think in thinks:
            spoken = ", spoken" if args.spoken else ""
            print(f"{args.set}{spoken}, thinking {'on' if think else 'off'}:", file=out, flush=True)

            def tell(r: Result) -> None:
                fine = (r.tools_ok or r.refusal_ok or r.chat_ok) and not r.wrong
                mark = "ok " if fine else "BAD"
                drop = f" | {r.reply}" if r.reply else ""
                if r.reply_dropped:
                    drop = f" | reply dropped: {'; '.join(r.reply_problems)}"
                if r.wrong:
                    drop += f" | wrong: {'; '.join(r.wrong)}"
                if r.heard is not None:
                    drop += f" heard {r.speech_seconds:.2f}s: {r.heard}"
                print(
                    f"  {mark} {r.id} {r.seconds:5.1f}s tries {r.attempts} "
                    f"{'refused:' + str(r.refusal) if r.refused else ','.join(r.blocks)}{drop}",
                    file=out,
                    flush=True,
                )

            report = run_eval(
                brain,
                model,
                questions,
                skills=skills,
                set_name=args.set,
                think=think,
                where=where,
                on_result=tell,
                hear=hear,
                answers=load_answers(QUESTIONS / "answers.json"),
            )
            path = write_report(report, config.paths.data_dir / "eval" / "screens")
            for line in totals_lines(report.totals()):
                print(f"  {line}", file=out)
            print(f"  written to {path}", file=out, flush=True)
    finally:
        brain.close()
    return 0


def _hearing(config: AppConfig) -> Callable[[str], tuple[str, float]]:
    """Piper reads a question into a WAV in memory, and Whisper transcribes it back."""
    speech = load_speech(voice_files(config.paths.data_dir))

    def hear(text: str) -> tuple[str, float]:
        started = time.perf_counter()
        heard = speech.transcriber.transcribe(speech.speaker.speak(text))
        return heard, round(time.perf_counter() - started, 2)

    return hear


__all__ = ["ScreenEvalError", "add_screens_commands"]
