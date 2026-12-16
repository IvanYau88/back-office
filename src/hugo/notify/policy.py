"""What may leave this machine as a notification, checked in code before every request.

- Only HTTPS on port 443, with certificate checks, to Discord's API host, with the bot token in
  the `Authorization` header and never in a URL, log, or error.
- Only these requests, each at a path built and re-checked here, in the one channel `.env`
  names: post a message; add the bot's own ✅ or ⏰ to a message it posted; and list who
  reacted to one of its messages with ✅ or ⏰. Nothing reads a message's text, and the bot
  needs no gateway connection and no message-content intent.
- The message is built here from counts alone, never from stored text, so it cannot carry a
  sender, subject, amount, or any part of an email. `check_message` refuses anything that is
  not one of these fixed sentences, and the payload holds the message and nothing else
  (`allowed_mentions` is empty, so it can ping no one).
- A reaction is read as one of two meanings, acknowledge or snooze, and only if the owner's
  own user id made it. Nothing else from Discord is kept, and nothing from it reaches a prompt.
"""

import re
from typing import Any, Literal
from urllib.parse import quote

from hugo.secret import Secret

API_HOST = "discord.com"
ALLOWED_HOSTS = frozenset({API_HOST})
HTTPS_PORT = 443
API_ROOT = "/api/v10"
USER_AGENT = "DiscordBot (https://hugo.invalid, 6.4)"  # Discord's form: (url, version)
TEST_MESSAGE = "Hugo test: notifications work."

ACK = "\N{WHITE HEAVY CHECK MARK}"
SNOOZE = "\N{ALARM CLOCK}"
Reaction = Literal["ack", "snooze"]
REACTIONS: dict[Reaction, str] = {"ack": ACK, "snooze": SNOOZE}
REACTION_LIMIT = 100  # users per reaction list; the owner is one of them or not

_SNOWFLAKE = re.compile(r"[1-9]\d{16,19}")
_TOKEN = re.compile(r"[A-Za-z0-9_.-]{50,120}")
_COUNT = r"[1-9]\d{0,3}"
_PART = re.compile(
    rf"(?P<n>{_COUNT}) (?P<what>emails? needs? you|Hugo jobs? needs? you|actions? waits? for you"
    rf"|applications? needs? a follow-up)"
)


class NotifyPolicyError(Exception):
    """A notification was refused by Hugo's policy. Nothing was sent. Never holds the token."""


def check_snowflake(text: str, what: str) -> str:
    """A Discord id: digits only, as Discord writes them."""
    value = text.strip()
    if _SNOWFLAKE.fullmatch(value) is None:
        raise NotifyPolicyError(f"{what} is not a Discord id (Developer Mode, Copy ID)")
    return value


def check_bot_token(token: Secret) -> Secret:
    if _TOKEN.fullmatch(token.reveal().strip()) is None:
        raise NotifyPolicyError("DISCORD_BOT_TOKEN is not a Discord bot token")
    return Secret(token.reveal().strip())


def _emoji(reaction: Reaction) -> str:
    return quote(REACTIONS[reaction], safe="")


def message_path(channel: str) -> str:
    return f"{API_ROOT}/channels/{check_snowflake(channel, 'the channel')}/messages"


def own_reaction_path(channel: str, message_id: str, reaction: Reaction) -> str:
    return f"{_message(channel, message_id)}/reactions/{_emoji(reaction)}/@me"


def reaction_list_path(channel: str, message_id: str, reaction: Reaction) -> str:
    return f"{_message(channel, message_id)}/reactions/{_emoji(reaction)}?limit={REACTION_LIMIT}"


def _message(channel: str, message_id: str) -> str:
    return f"{message_path(channel)}/{check_snowflake(message_id, 'the message')}"


def check_request(method: str, path: str, *, channel: str) -> str:
    """`path`, if `method path` is one of the bot's few requests, in `channel`."""
    base = re.escape(message_path(channel))
    emoji = "|".join(re.escape(_emoji(r)) for r in REACTIONS)
    allowed = {
        "POST": rf"{base}",
        "PUT": rf"{base}/{_SNOWFLAKE.pattern}/reactions/(?:{emoji})/@me",
        "GET": rf"{base}/{_SNOWFLAKE.pattern}/reactions/(?:{emoji})\?limit={REACTION_LIMIT}",
    }
    pattern = allowed.get(method)
    if pattern is None or re.fullmatch(pattern, path) is None:
        raise NotifyPolicyError("Hugo's Discord bot may not make that request")
    return path


BRIEF = "your morning brief is ready"


def message(
    *, emails: int, jobs: int, actions: int = 0, followups: int = 0, brief: bool = False
) -> str:
    """The one sentence for these counts, such as "2 emails need you and 1 action waits for
    you, check Hugo." Code writes it; nothing stored goes in it."""
    counted = emails + jobs + actions + followups
    if min(emails, jobs, actions, followups) < 0 or (counted == 0 and not brief):
        raise NotifyPolicyError("a notification needs something to tell")
    return check_message(_sentence(emails, jobs, actions, followups, brief))


def _sentence(emails: int, jobs: int, actions: int, followups: int = 0, brief: bool = False) -> str:
    parts = []
    if emails:
        parts.append("1 email needs you" if emails == 1 else f"{emails} emails need you")
    if jobs:
        parts.append("1 Hugo job needs you" if jobs == 1 else f"{jobs} Hugo jobs need you")
    if actions:
        parts.append(
            "1 action waits for you" if actions == 1 else f"{actions} actions wait for you"
        )
    if followups:
        parts.append(
            "1 application needs a follow-up"
            if followups == 1
            else f"{followups} applications need a follow-up"
        )
    if brief:  # a fixed phrase with no number: a brief never says what is in it
        parts.append(BRIEF if parts else BRIEF.capitalize())
    head = ", ".join(parts[:-1])
    text = f"{head} and {parts[-1]}" if head else parts[-1]
    return f"{text}, check Hugo."


def check_message(text: str) -> str:
    """`text`, if it is exactly the sentence `message` builds for its own counts."""
    if text == TEST_MESSAGE:
        return text
    counts = {"email": 0, "job": 0, "action": 0, "application": 0}
    for match in _PART.finditer(text):
        word = match.group("what").split()[0].rstrip("s")
        key = "job" if word == "Hugo" else word
        if counts[key]:
            raise NotifyPolicyError("a notification may only be one of Hugo's fixed sentences")
        counts[key] = int(match.group("n"))
    brief = BRIEF in text.lower()
    if (not any(counts.values()) and not brief) or text != _sentence(
        counts["email"], counts["job"], counts["action"], counts["application"], brief
    ):
        raise NotifyPolicyError("a notification may only be one of Hugo's fixed sentences")
    return text


def payload(text: str) -> dict[str, Any]:
    return {"content": check_message(text), "allowed_mentions": {"parse": []}}


def owner_reacted(users: object, owner_id: str) -> bool:
    """Whether the owner is among the users a reaction list returned. Only ids are read: no
    name, and bots (Hugo's own reaction among them) never count."""
    if not isinstance(users, list):
        raise NotifyPolicyError("Discord's reaction list was not a list")
    for user in users:
        if not isinstance(user, dict) or user.get("bot") is True:
            continue
        if str(user.get("id", "")) == owner_id:
            return True
    return False
