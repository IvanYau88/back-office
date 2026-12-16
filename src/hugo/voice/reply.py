"""What Hugo says aloud on a call: only text that code wrote, or the summary that already
passed its checks. Figures come from the stored answer, which code fetched and formatted;
never an email's subject or sender, which stay on screen.

The board's side: this never imports the model or the speech libraries.
"""

import io
import wave

from hugo.screens.render import REFUSALS
from hugo.screens.store import INVALID_PLAN, Question
from hugo.screens.tools import Data

SAID_PER_BLOCK = 4  # figures read aloud from one block; the rest are on screen
ON_SCREEN = "The rest is on screen."

# Fixed lines for a turn that never became a question.
PHRASES = {
    "missed": "Sorry, I did not catch that. Try again.",
    "unusable": "I could not use that question. Try asking it another way.",
    "failed": "I could not answer that: the local model did not reply. Try again later.",
}


def spoken_reply(question: Question) -> str:
    """The reply to a question the worker finished: a refusal, the summary, or figures."""
    if question.status == "refused":
        return REFUSALS.get(question.refusal or INVALID_PLAN, REFUSALS[INVALID_PLAN])
    if question.status != "answered" or question.answer is None:
        return PHRASES["failed"]
    if question.summary:
        return question.summary
    blocks = [b.data for b in question.answer.blocks]
    if not blocks:
        return ON_SCREEN
    said = _block(blocks[0])
    return f"{said} {ON_SCREEN}" if len(blocks) > 1 else said


def _block(data: Data) -> str:
    title = data.title.rstrip(".")
    figures = [f"{s.label}, {s.text}" for s in data.stats] or [
        f"{c.label}, {c.text}" for c in data.counts
    ]
    if figures:
        shown = "; ".join(figures[:SAID_PER_BLOCK])
        left = len(figures) - SAID_PER_BLOCK
        more = f"; and {left} more" if left > 0 else ""
        return f"{title}: {shown}{more}."
    if data.series_text:
        return f"{title}: latest, {data.series_text[-1]}."
    entries = len(data.rows) or len(data.items)
    if entries:
        return f"{title}: {entries} {'entry' if entries == 1 else 'entries'}, on screen."
    return data.empty


def silence_wav(seconds: float = 0.1) -> bytes:
    """A short silent WAV: board.js plays it on the call button's tap, which lets a phone play
    the call's replies later. Written by code; no speech engine needed."""
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16_000)
        wav.writeframes(b"\x00\x00" * int(16_000 * seconds))
    return out.getvalue()
