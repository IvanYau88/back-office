"""`hugo voice serve` and `hugo voice say`."""

import argparse
import signal
import time
from pathlib import Path
from typing import Any, NoReturn, TextIO

from hugo.board.server import check_token
from hugo.config import AppConfig
from hugo.voice.files import SAMPLE_TEXT, SAMPLES_DIR, installed_voices, voice_files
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
    voice.add_parser(
        "samples",
        help="read the same first-person sample with every installed voice, for Settings",
    ).set_defaults(handler=_samples)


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


def _samples(args: argparse.Namespace, config: AppConfig, out: TextIO) -> int:
    """One WAV per installed voice, at its fixed name under `data/voice/samples/`, which the
    board's Settings page plays. Every voice is checked against its pins before it speaks."""
    data_dir = config.paths.data_dir
    speech = load_speech(voice_files(data_dir))
    folder = data_dir / SAMPLES_DIR
    folder.mkdir(parents=True, exist_ok=True)
    for voice in installed_voices(data_dir):
        started = time.perf_counter()
        voice.sample(data_dir).write_bytes(speech.speaker.speak(SAMPLE_TEXT, voice.key))
        took = time.perf_counter() - started
        print(f"{voice.key:24} {took:5.2f}s  {voice.name}", file=out, flush=True)
    return 0


__all__ = ["add_voice_commands"]
