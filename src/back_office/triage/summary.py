"""The summary step's model seam, and the checks that keep its output honest.

A `Summarizer` is a model that reads one message and returns a short summary with quotes. It is
a seam only: this stage ships no real one, and tests use a scripted fake. A summarizer runs on
this machine. It is given the message text and nothing else, and it has no route to the cloud
backend, whose only route is `CloudGate.ask` inside `decide()`.

Its answer is untrusted model output. It is accepted only if every quote kept from it appears
verbatim in the message, and at least one does. Anything else is dropped, and the workflow
writes a summary from code instead, so a model that invents a quote cannot put it on the board.
"""

from dataclasses import dataclass
from typing import Protocol

from back_office.tasks import MAX_SUMMARY_WORDS, one_line, truncate_words

MAX_QUOTES = 3
MAX_QUOTE_CHARS = 300


class RawSummary:
    """A summarizer's answer exactly as it came back, unchecked. Both values are raw model
    output, which can echo the mail, so the repr shows neither, and it is deliberately not a
    dataclass, like `RawAnswer`: `asdict`, which `LogRecord.to_json` uses, would otherwise copy
    the values into a log line. It cannot be changed after it is made.
    """

    __slots__ = ("quotes", "text")

    text: object
    quotes: object

    def __init__(self, text: object, quotes: object) -> None:
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "quotes", quotes)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("a RawSummary cannot be changed")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("a RawSummary cannot be changed")

    def __repr__(self) -> str:
        return "RawSummary()"

    def __copy__(self) -> RawSummary:
        return self  # immutable, so a copy is the same answer

    def __deepcopy__(self, memo: dict[int, object]) -> RawSummary:
        return self


class Summarizer(Protocol):
    """Reads one message's text on this machine. It raises any `Exception` when it fails."""

    @property
    def model(self) -> str: ...

    def summarize(self, message_text: str) -> RawSummary: ...


@dataclass(frozen=True)
class CheckedSummary:
    text: str  # one line, within the word cap
    quotes: tuple[str, ...]  # each verbatim in the message, one line each


def check_summary(raw: object, message_text: str) -> CheckedSummary | None:
    """The summary and its verified quotes, or None if there is nothing to trust."""
    if type(raw) is not RawSummary:
        return None
    text, quotes = raw.text, raw.quotes
    if type(text) is not str or not one_line(text):
        return None
    if not isinstance(quotes, list | tuple):
        return None
    haystack = one_line(message_text)
    kept: list[str] = []
    for quote in quotes:
        if type(quote) is not str:
            continue
        line = one_line(quote)
        if line and len(line) <= MAX_QUOTE_CHARS and line in haystack and line not in kept:
            kept.append(line)
    if not kept:
        return None
    # `truncate_words` adds a " ..." word, so cut one word short of the cap.
    return CheckedSummary(
        truncate_words(one_line(text), MAX_SUMMARY_WORDS - 1), tuple(kept[:MAX_QUOTES])
    )
