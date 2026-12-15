"""What may leave this machine as a notification, checked in code before every send.

- Only HTTPS on port 443, with certificate checks, to an allow-listed Discord host, at a path
  that is exactly a webhook (`/api/webhooks/<id>/<token>`), with no query or fragment.
- The message is built here from counts alone, never from stored text, so it cannot carry a
  sender, subject, amount, or any part of an email. `check_message` refuses anything that is
  not one of these fixed sentences, and the payload holds the message and nothing else
  (`allowed_mentions` is empty, so it can ping no one).
"""

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from hugo.secret import Secret

ALLOWED_HOSTS = frozenset({"discord.com", "discordapp.com"})
HTTPS_PORT = 443
_WEBHOOK_PATH = re.compile(r"/api/webhooks/\d{5,25}/[A-Za-z0-9_-]{20,200}")
TEST_MESSAGE = "Hugo test: notifications work."
_COUNT = r"[1-9]\d{0,3}"
_PART = re.compile(
    rf"(?P<n>{_COUNT}) (?P<what>emails? needs? you|Hugo jobs? needs? you|actions? waits? for you)"
)


class NotifyPolicyError(Exception):
    """A notification was refused by Hugo's policy. Nothing was sent. Never holds the URL."""


@dataclass(frozen=True)
class Webhook:
    """A checked webhook: where to connect, and the path, which holds the token."""

    host: str
    path: Secret


def check_webhook(url: Secret) -> Webhook:
    parts = urlsplit(url.reveal().strip())
    if parts.scheme != "https":
        raise NotifyPolicyError("the webhook must use https")
    if parts.hostname not in ALLOWED_HOSTS:
        raise NotifyPolicyError("the webhook host is not an allowed Discord host")
    if parts.port not in (None, HTTPS_PORT) or parts.username or parts.password:
        raise NotifyPolicyError("the webhook must use port 443 and carry no login")
    if parts.query or parts.fragment or _WEBHOOK_PATH.fullmatch(parts.path) is None:
        raise NotifyPolicyError("the webhook URL is not a Discord webhook path")
    return Webhook(host=parts.hostname, path=Secret(parts.path))


def message(*, emails: int, jobs: int, actions: int = 0) -> str:
    """The one sentence for these counts, such as "2 emails need you and 1 action waits for
    you, check Hugo." Code writes it; nothing stored goes in it."""
    if min(emails, jobs, actions) < 0 or emails + jobs + actions == 0:
        raise NotifyPolicyError("a notification needs something to tell")
    return check_message(_sentence(emails, jobs, actions))


def _sentence(emails: int, jobs: int, actions: int) -> str:
    parts = []
    if emails:
        parts.append("1 email needs you" if emails == 1 else f"{emails} emails need you")
    if jobs:
        parts.append("1 Hugo job needs you" if jobs == 1 else f"{jobs} Hugo jobs need you")
    if actions:
        parts.append(
            "1 action waits for you" if actions == 1 else f"{actions} actions wait for you"
        )
    head = ", ".join(parts[:-1])
    text = f"{head} and {parts[-1]}" if head else parts[-1]
    return f"{text}, check Hugo."


def check_message(text: str) -> str:
    """`text`, if it is exactly the sentence `message` builds for its own counts."""
    if text == TEST_MESSAGE:
        return text
    counts = {"email": 0, "job": 0, "action": 0}
    for match in _PART.finditer(text):
        word = match.group("what").split()[0].rstrip("s")
        key = "job" if word == "Hugo" else word
        if counts[key]:
            raise NotifyPolicyError("a notification may only be one of Hugo's fixed sentences")
        counts[key] = int(match.group("n"))
    if not any(counts.values()) or text != _sentence(
        counts["email"], counts["job"], counts["action"]
    ):
        raise NotifyPolicyError("a notification may only be one of Hugo's fixed sentences")
    return text


def payload(text: str) -> dict[str, Any]:
    return {"content": check_message(text), "allowed_mentions": {"parse": []}}
