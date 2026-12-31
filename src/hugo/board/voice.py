"""A call on Ask Hugo: the board's side of voice.

board.js sends one recorded utterance at a time. The board relays it to the voice service on
127.0.0.1 (`hugo.voice.client`), which transcribes it in memory, and stores the text as an
ordinary Ask Hugo question; the worker answers it like a typed one. The reply is read aloud
from text code wrote or the summary that passed its checks (`hugo.voice.reply`).

Voice only asks: nothing here approves, moves mail, or acts, and nothing here imports the
model or the speech libraries. The recording is never stored or logged.
"""

from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus
from typing import Any

from hugo.brain.store import Brain
from hugo.screens.store import ASK_SKILL, add_question, question
from hugo.voice.client import HeardError, VoiceClient, VoiceOffError
from hugo.voice.files import DEFAULT_VOICE
from hugo.voice.reply import PHRASES, silence_wav, spoken_reply
from hugo.voice.service import AUDIO_TYPES

MAX_RECORDING = 2_000_000  # bytes: board.js cuts an utterance at 20 seconds, far below this
VOICE_OFF = "Voice is off on this PC: start it with `hugo voice serve`."
HUSH = silence_wav()


@dataclass(frozen=True)
class Reply:
    status: HTTPStatus
    body: bytes
    content_type: str


def recording_type(header: str | None) -> str | None:
    """The recording's media type, if the voice service reads it; codecs are ignored."""
    kind = (header or "").split(";")[0].strip().lower()
    return kind if kind in AUDIO_TYPES else None


def ask_by_voice(
    brain: Brain,
    client: VoiceClient,
    audio: bytes,
    kind: str,
    *,
    now: datetime,
    conversation: int | None = None,
) -> tuple[HTTPStatus, dict[str, Any]]:
    """Transcribe one utterance and store it as a question. Never an action."""
    try:
        text = client.transcribe(audio, kind)
    except HeardError as exc:
        return HTTPStatus.OK, {"say": "unusable", "error": f"{exc}."}
    except VoiceOffError:
        return HTTPStatus.SERVICE_UNAVAILABLE, {"error": VOICE_OFF}
    if not text.strip():
        return HTTPStatus.OK, {"say": "missed", "error": "I didn't catch that."}
    try:
        with brain.run(ASK_SKILL, dry_run=False) as run:
            asked = add_question(brain, run, text, now=now, conversation=conversation)
    except ValueError as exc:
        return HTTPStatus.OK, {"say": "unusable", "error": str(exc).capitalize() + "."}
    return HTTPStatus.OK, {"id": asked}


def call_status(brain: Brain, question_id: int) -> dict[str, Any]:
    """Whether the worker finished a question: pending, answered, refused, or failed.
    `found` says that a pending question's figures are ready to show."""
    asked = question(brain, question_id)
    if asked is None:
        return {"status": "missing"}
    if asked.status == "pending":
        failed = asked.event_status == "needs_owner"
        return {"status": "failed" if failed else "pending", "found": asked.answer is not None}
    return {"status": asked.status}


def reply_text(brain: Brain, *, question_id: int | None, say: str | None) -> str | None:
    """What Hugo says: a finished question's reply, or one of the fixed phrases."""
    if say is not None:
        return PHRASES.get(say)
    if question_id is None:
        return None
    asked = question(brain, question_id)
    if asked is None or (asked.status == "pending" and asked.event_status != "needs_owner"):
        return None
    return spoken_reply(asked)


def speak(client: VoiceClient, text: str, voice: str = DEFAULT_VOICE) -> Reply:
    try:
        return Reply(HTTPStatus.OK, client.speak(text, voice), "audio/wav")
    except VoiceOffError:
        return Reply(HTTPStatus.SERVICE_UNAVAILABLE, VOICE_OFF.encode(), "text/plain")
