"""Small talk on Ask Hugo: a greeting, thanks, a mic test, or "what can you do?".

Code spots it before any plan, from a fixed vocabulary, and answers with a fixed first-person
reply: no model call, no tool, no figure. A question is small talk only when every word in it
is small talk, so "hi, what's my latest email?" still goes to the planner.
This module never imports the model, so the board can use it.
"""

import re
from collections.abc import Callable
from enum import StrEnum


class Chat(StrEnum):
    GREETING = "greeting"
    HOW_ARE_YOU = "how_are_you"
    TESTING = "testing"
    THANKS = "thanks"
    CAPABILITIES = "capabilities"


_GREETING = {
    "hello",
    "hi",
    "hey",
    "hiya",
    "howdy",
    "yo",
    "good",
    "morning",
    "afternoon",
    "evening",
    "there",
    "hugo",
}
_HOW = {"how", "are", "you", "doing", "is", "it", "going", "what's", "up", "whats", "sup"}
_TESTING = {
    "test",
    "testing",
    "tested",
    "just",
    "a",
    "this",
    "is",
    "one",
    "two",
    "three",
    "four",
    "five",
    "1",
    "2",
    "3",
    "123",
    "mic",
    "microphone",
    "check",
    "checking",
    "can",
    "you",
    "hear",
    "me",
    "do",
    "does",
    "work",
    "working",
}
_THANKS = {
    "thanks",
    "thank",
    "you",
    "cheers",
    "ta",
    "ok",
    "okay",
    "great",
    "cool",
    "nice",
    "perfect",
    "awesome",
    "got",
    "it",
    "much",
    "so",
    "very",
    "bye",
    "goodbye",
    "later",
    "see",
    "ya",
    "night",
    "that's",
    "that",
    "it's",
    "was",
    "helpful",
    "good",
    "really",
    "lovely",
    "brilliant",
    "excellent",
    "alright",
    "all",
    "right",
    "appreciate",
    "appreciated",
}
_CAPABILITIES = {
    "what",
    "can",
    "could",
    "you",
    "do",
    "i",
    "ask",
    "help",
    "who",
    "are",
    "is",
    "it",
    "that",
    "your",
    "job",
    "about",
    "for",
    "me",
    "things",
    "kind",
    "of",
    "questions",
    "with",
}
_VOCABULARY = _GREETING | _HOW | _TESTING | _THANKS | _CAPABILITIES
_WORD = re.compile(r"[a-z0-9']+")


def small_talk(question: str) -> Chat | None:
    """Which kind of small talk the question is, or None if any word in it asks for more."""
    words = [
        w.strip("'")
        for w in _WORD.findall(question.casefold().replace("\N{RIGHT SINGLE QUOTATION MARK}", "'"))
    ]
    words = [w for w in words if w]
    if not words or len(words) > 12 or any(w not in _VOCABULARY for w in words):
        return None
    said = set(words)
    for kind, fits in _KINDS:
        if fits(said):
            return kind
    return None


# The first rule that fits names the kind; every word was already checked to be small talk.
_KINDS: tuple[tuple[Chat, Callable[[set[str]], bool]], ...] = (
    (
        Chat.CAPABILITIES,
        lambda s: bool(s & {"help", "who"}) or ("what" in s and bool(s & {"do", "ask"})),
    ),
    (
        Chat.TESTING,
        lambda s: bool(s & {"test", "testing", "tested", "mic", "microphone", "hear", "checking"}),
    ),
    (
        Chat.THANKS,
        lambda s: bool(
            s
            & {
                "thanks",
                "thank",
                "cheers",
                "ta",
                "bye",
                "goodbye",
                "ok",
                "okay",
                "great",
                "cool",
                "appreciate",
            }
            | s & {"nice", "perfect", "awesome", "got", "later", "night", "helpful", "lovely"}
            | s & {"brilliant", "excellent", "alright", "appreciated"}
        ),
    ),
    (Chat.HOW_ARE_YOU, lambda s: "how" in s or bool(s & {"up", "sup"})),
    (Chat.GREETING, lambda s: bool(s & _GREETING)),
)


ASK_ME = "Ask me about your mail, your job applications, or your money."

# The replies, in the first person. Fixed text: no figure, date, or stored value.
REPLIES = {
    Chat.GREETING: f"Hi! I'm here. {ASK_ME}",
    Chat.HOW_ARE_YOU: f"I'm doing well, thanks for asking. {ASK_ME}",
    Chat.TESTING: "I can hear you loud and clear. Ask me something, like what needs you today.",
    Chat.THANKS: "You're welcome. I'm here whenever you want to ask something else.",
    Chat.CAPABILITIES: (
        "I can tell you what came in by mail, how last night's sort went, where your job "
        "applications stand, and how your money is doing. Type open and a program's name, and "
        "I open it on your PC and click through what you ask while you watch. Type move, a "
        "company, and a stage, and I move it."
    ),
}


def chat_reply(chat: Chat | str, owner: str | None = None) -> str:
    """The reply to one kind of small talk; a greeting uses the owner's first name if set."""
    kind = Chat(chat)
    text = REPLIES[kind]
    first = (owner or "").split()[0] if (owner or "").strip() else ""
    if kind is Chat.GREETING and first:
        text = f"Hi {first}! I'm here. {ASK_ME}"
    return text


__all__ = ["ASK_ME", "REPLIES", "Chat", "chat_reply", "small_talk"]
