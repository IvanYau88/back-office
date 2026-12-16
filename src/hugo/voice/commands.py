"""`hugo voice serve` and `hugo voice say`."""

import argparse
import signal
import time
from pathlib import Path
from typing import Any, NoReturn, TextIO

from hugo.board.server import check_token
from hugo.config import AppConfig
from hugo.voice.files import voice_files
from hugo.voice.service import LISTEN, serve
from hugo.voice.speech import load_speech
from hugo.wiring import board_token


def add_voice_commands(groups: Any) -> None:
    voice = groups.add_parser("voice", help="speech for a call on The Hub").add_subparsers(
        dest="voice_command", required=True
    )
    voice.add_parser(
        "serve", help="serve speech to text and text to speech on 127.0.0.1, for the board"
    ).set_defaults(handler=_serve)
    say = voice.add_parser("say", help="read a line aloud into a WAV file and transcribe it back")
    say.add_argument("text", help="the line to read")
    say.add_argument("--out", type=Path, required=True, help="the WAV file to write")
    say.set_defaults(handler=_say)


def _terminate(signum: int, frame: object) -> NoReturn:
    raise SystemExit(128 + signum)


def _serve(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    signal.signal(signal.SIGTERM, _terminate)
    token = check_token(board_token(config))
    speech = load_speech(voice_files(config.paths.data_dir))
    server = serve(speech, token, port=config.voice.port)
    print(
        f"voice on http://{LISTEN}:{config.voice.port}/ ({speech.describe})", file=out, flush=True
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _say(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    """A check by ear and by number that both engines work on this PC."""
    speech = load_speech(voice_files(config.paths.data_dir))
    started = time.perf_counter()
    wav = speech.speaker.speak(args.text)
    spoke = time.perf_counter() - started
    args.out.write_bytes(wav)
    started = time.perf_counter()
    heard = speech.transcriber.transcribe(wav)
    listened = time.perf_counter() - started
    print(f"spoke in {spoke:.2f}s, wrote {args.out}", file=out)
    print(f"heard in {listened:.2f}s: {heard}", file=out)
    return 0 if heard else 1


__all__ = ["add_voice_commands"]
