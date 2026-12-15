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
_MESSAGES = (
    re.compile(r"(1 email needs|([2-9]|[1-9]\d{1,3}) emails need) you, check Hugo\."),
    re.compile(r"(1 Hugo job needs|([2-9]|[1-9]\d{1,3}) Hugo jobs need) you, check Hugo\."),
    re.compile(
        r"(1 email needs|([2-9]|[1-9]\d{1,3}) emails need) you and "
        r"(1 Hugo job needs|([2-9]|[1-9]\d{1,3}) Hugo jobs need) you too, check Hugo\."
    ),
    re.compile(re.escape(TEST_MESSAGE)),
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


def message(*, emails: int, jobs: int) -> str:
    """The one sentence for these counts. Code writes it; nothing stored goes in it."""
    if emails < 0 or jobs < 0 or emails + jobs == 0:
        raise NotifyPolicyError("a notification needs something to tell")
    email_part = "1 email needs" if emails == 1 else f"{emails} emails need"
    job_part = "1 Hugo job needs" if jobs == 1 else f"{jobs} Hugo jobs need"
    if emails and jobs:
        text = f"{email_part} you and {job_part} you too, check Hugo."
    else:
        text = f"{email_part if emails else job_part} you, check Hugo."
    return check_message(text)


def check_message(text: str) -> str:
    if not any(pattern.fullmatch(text) for pattern in _MESSAGES):
        raise NotifyPolicyError("a notification may only be one of Hugo's fixed sentences")
    return text


def payload(text: str) -> dict[str, Any]:
    return {"content": check_message(text), "allowed_mentions": {"parse": []}}
